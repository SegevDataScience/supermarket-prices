"""Price history in Parquet + zstd: a full snapshot once a month and a small delta every day.

A *snapshot* is every published branch's prices as of one day: for each branch, its newest accepted price file up
to 7 days old (the same rule the build uses). It is two files:

  <name>.parquet        facts, one row per price: code, store ("chain:id"), dup (n-th time the code appears in that
                        file), price and unit price as integer agorot, var (the product variant id); one row group per
                        branch (store order), sorted by code inside it; dictionary encoding on, zstd level 19
  <name>.items.parquet  the variant dimension: var -> name, quantity, unit, weighted flag, manufacturer - each distinct
                        description once, not repeated per row. Variant ids are stable: a registry carried from day to
                        day (the "state" snapshot holds every variant seen); a monthly full keeps only the ones it uses.
  branch table (file name, file day, store check) in the facts file's metadata.

A *delta* holds only what changed since the previous snapshot (op "u" = added/changed, "d" = gone), keyed by
(code, store, dup), plus the variants that are new that day. Deltas and fulls are computed with vectorized joins
(pyarrow), so a small VM handles them.

    snapshot(cache, refs, day, path, registry=None)   -> {"branches", "rows", "new_vars"}
    delta(prev, cur, path)                            -> {"upserts", "deletes", "branches"}
    apply(base, deltas, path)                         -> (branches, rows)
    to_cache(path, cache)                             per-branch TSV files again (restore / 7-day fallback)
    rows_of(path)                                     {ref: sorted normalized rows} - to compare two snapshots
"""
import hashlib
import json
import re
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "family"))
import integrity as I  # noqa: E402

NCOL = 8  # fresh_prices.COLS: code, name, price, quantity, unit, weighted, unit price, manufacturer
FACT = pa.schema([("code", pa.string()), ("store", pa.string()), ("dup", pa.int8()), ("price", pa.int32()),
                  ("uprice", pa.int32()), ("var", pa.int32())])
DELTA = pa.schema([("op", pa.string())] + list(FACT))
ITEMS = pa.schema([("var", pa.int32()), ("name", pa.string()), ("qty", pa.string()), ("unit", pa.string()),
                   ("weighted", pa.string()), ("manufacturer", pa.string())])
KEY = ["code", "store", "dup"]
WRITE = {"compression": "zstd", "compression_level": 19, "use_dictionary": True, "row_group_size": 1 << 20}


def items_path(p):
    p = Path(p)
    return p.with_name(p.stem + ".items.parquet")


def agorot(s):
    s = (s or "").strip()
    if not s or not re.fullmatch(r"\d+(\.\d+)?", s):  # anything that isn't a plain price (e.g. "''") is no price
        return None
    whole, _, frac = s.partition(".")
    return int(whole or 0) * 100 + int((frac + "00")[:2])


def norm(s):
    """One spelling per description, whatever the source (direct parse / Kaggle CSV): trimmed, single spaces, numbers
    without trailing zeros ("1.00" = "1") - so switching a chain's source alone creates no delta rows."""
    s = " ".join((s or "").split())
    if re.fullmatch(r"\d+(\.\d+)?", s):
        s = s.rstrip("0").rstrip(".") if "." in s else s
    return s


def money(a):
    return "" if a is None else f"{a // 100}.{a % 100:02d}"


class Registry:
    """variant description -> stable id (ids only grow)."""

    def __init__(self, items_file=None):
        self.ids, self.rows, self.new = {}, [], []
        if items_file and Path(items_file).exists():
            t = pq.read_table(items_file).to_pydict()
            for i, v in enumerate(t["var"]):
                desc = tuple(t[c][i] for c in ("name", "qty", "unit", "weighted", "manufacturer"))
                self.ids[self._h(desc)] = v
                self.rows.append((v, *desc))
        self.next = max((r[0] for r in self.rows), default=-1) + 1

    @staticmethod
    def _h(desc):
        return hashlib.blake2b("\x1f".join(desc).encode(), digest_size=8).digest()

    def id(self, desc):
        h = self._h(desc)
        v = self.ids.get(h)
        if v is None:
            v = self.ids[h] = self.next
            self.next += 1
            self.rows.append((v, *desc))
            self.new.append((v, *desc))
        return v


def _items_table(rows):
    rows = sorted(rows)
    return pa.table({"var": [r[0] for r in rows], **{c: [r[i + 1] for r in rows] for i, c in
                                                     enumerate(("name", "qty", "unit", "weighted", "manufacturer"))}},
                    schema=ITEMS)


def _write(table, path, meta, schema):
    table = table.cast(schema).replace_schema_metadata({k: json.dumps(v) for k, v in meta.items()})
    pq.write_table(table, path, **WRITE)


def _meta(path):
    kv = pq.ParquetFile(path).schema_arrow.metadata or {}
    return {k.decode(): json.loads(v) for k, v in kv.items() if k != b"ARROW:schema"}


def snapshot(cache, refs, day, path, registry=None):
    """refs: ["chain:store_id", ...]; registry: the previous snapshot's items file (keeps variant ids stable).
    Writes path (facts), items_path(path) (the variants this snapshot uses) and items_path(path)+registry update
    via the returned Registry. Returns stats."""
    cache, reg = Path(cache), Registry(registry)

    def branch_rows(ref):
        """(columns, file info) of one branch, or None - Python objects for one branch at a time."""
        chain, sid = ref.split(":")
        found = I.find_tsv(cache, chain, sid, day)
        if not found:
            return None
        tsv, fday = found
        src = tsv.with_suffix(".src")
        fname, check = (src.read_text(encoding="utf-8").split("\t") + [""])[:2] if src.exists() else ("", "")
        seen, cols = {}, {c: [] for c in FACT.names}
        for line in tsv.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            p = (line.rstrip("\r").split("\t") + [""] * NCOL)[:NCOL]
            price = agorot(p[2])
            if price is None:
                continue
            d = seen.get(p[0], 0)
            seen[p[0]] = d + 1
            cols["code"].append(p[0])
            cols["store"].append(ref)
            cols["dup"].append(d)
            cols["price"].append(price)
            cols["uprice"].append(agorot(p[6]))
            cols["var"].append(reg.id(tuple(norm(x) for x in (p[1], p[3], p[4], p[5], p[7]))))
        if not cols["code"]:
            return None
        return cols, {"day": I.file_day(tsv, fday), "file": fname.strip(), "check": check.strip(), "rows": len(cols["code"])}

    # pass 1: the branches' file info (it goes into the file's metadata, written first) and the variant ids;
    # pass 2: each branch parsed again, sorted, written as its own row group - memory: ONE branch, never the whole
    # table (02.12.2026: the PC relay's concat + sort of 4 chains hit its 500 MB cap - ArrowMemoryError)
    refs, branches, used, rows = sorted(set(refs)), {}, set(), 0
    for ref in refs:
        b = branch_rows(ref)
        if b:
            branches[ref] = b[1]
            used.update(b[0]["var"])
    schema = FACT.with_metadata({k: json.dumps(v) for k, v in {"branches": branches, "day": day}.items()})
    with pq.ParquetWriter(path, schema, **{k: v for k, v in WRITE.items() if k != "row_group_size"}) as w:
        for ref in refs:
            if ref not in branches:
                continue
            cols, _ = branch_rows(ref)
            t = pa.table(cols, schema=FACT).sort_by([("code", "ascending"), ("dup", "ascending")])
            w.write_table(t.replace_schema_metadata(schema.metadata))
            rows += t.num_rows
            del cols, t
    pq.write_table(_items_table([r for r in reg.rows if r[0] in used]), items_path(path), **WRITE)
    return {"branches": len(branches), "rows": rows, "new_vars": len(reg.new), "registry": reg}


def save_registry(reg, path):
    """The cumulative variant registry (all ids ever given) - kept in the state, not in the monthly history."""
    pq.write_table(_items_table(reg.rows), path, **WRITE)


def _keyed(t):
    return t.select(KEY + ["price", "uprice", "var"]).cast(pa.schema([f for f in FACT]))


def delta(prev, cur, path, new_vars=None):
    """What changed from snapshot prev to cur. new_vars: rows (var, desc...) first seen in cur (from snapshot())."""
    a, b = _keyed(pq.read_table(prev)), _keyed(pq.read_table(cur))
    j = b.join(a, keys=KEY, join_type="full outer", left_suffix="", right_suffix="_old")
    gone = pc.is_null(j["price"])
    changed = pc.or_(pc.is_null(j["price_old"]),
                     pc.or_(pc.not_equal(j["price"], j["price_old"]),
                            pc.or_(pc.not_equal(pc.fill_null(j["uprice"], -1), pc.fill_null(j["uprice_old"], -1)),
                                   pc.not_equal(j["var"], j["var_old"]))))
    changed = pc.and_(pc.invert(gone), pc.fill_null(changed, True))
    up = j.filter(changed).select(FACT.names)
    dl = j.filter(gone).select(KEY)
    up = up.add_column(0, "op", pa.array(["u"] * up.num_rows, pa.string()))
    dl = pa.table({"op": pa.array(["d"] * dl.num_rows, pa.string()), **{k: dl[k] for k in KEY},
                   "price": pa.nulls(dl.num_rows, pa.int32()), "uprice": pa.nulls(dl.num_rows, pa.int32()),
                   "var": pa.nulls(dl.num_rows, pa.int32())}, schema=DELTA)
    out = pa.concat_tables([up.cast(DELTA), dl]).sort_by([("code", "ascending"), ("store", "ascending")])
    m = _meta(cur)
    _write(out, path, {"branches": m["branches"], "day": m["day"], "base_day": _meta(prev)["day"]}, DELTA)
    pq.write_table(_items_table(new_vars or []), items_path(path), **WRITE)
    return {"upserts": up.num_rows, "deletes": dl.num_rows, "branches": len(m["branches"])}


def apply(base, deltas, path):
    """base snapshot + delta files (in day order) -> snapshot at path (+ its items file). Returns (branches, rows)."""
    t = _keyed(pq.read_table(base))
    items = [pq.read_table(items_path(base))]
    m = _meta(base)
    for d in deltas:
        dt = pq.read_table(d)
        t = t.join(dt.select(KEY), keys=KEY, join_type="left anti")
        t = pa.concat_tables([t, _keyed(dt.filter(pc.equal(dt["op"], "u")).drop_columns(["op"]))])
        items.append(pq.read_table(items_path(d)))
        m = _meta(d)
    keep = pa.array(list(m["branches"]), pa.string())
    t = t.filter(pc.is_in(t["store"], value_set=keep))
    t = t.sort_by([("code", "ascending"), ("store", "ascending"), ("dup", "ascending")])
    _write(t, path, {"branches": m["branches"], "day": m["day"]}, FACT)
    it = pa.concat_tables(items)
    used = pc.is_in(it["var"], value_set=pc.unique(t["var"]))
    it = it.filter(used)
    rows = {r["var"]: r for r in it.to_pylist()}  # same var -> same description in every file
    pq.write_table(_items_table([(v, r["name"], r["qty"], r["unit"], r["weighted"], r["manufacturer"])
                                 for v, r in rows.items()]), items_path(path), **WRITE)
    return len(m["branches"]), t.num_rows


def _by_store(path):
    """{ref: [(code, dup, price, uprice, var), ...]} in one pass (the table sorted by store)."""
    t = pq.read_table(path).sort_by([("store", "ascending"), ("dup", "ascending")])
    d = t.to_pydict()
    out = {}
    for i, ref in enumerate(d["store"]):
        out.setdefault(ref, []).append((d["code"][i], d["dup"][i], d["price"][i], d["uprice"][i], d["var"][i]))
    return out


def _items(path):
    t = pq.read_table(items_path(path)).to_pydict()
    return {v: tuple(t[c][i] for c in ("name", "qty", "unit", "weighted", "manufacturer")) for i, v in enumerate(t["var"])}


def to_cache(path, cache):
    """Write the snapshot as per-branch TSV/.date/.src files (they count as checked: they passed when first read)."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    m, items = _meta(path), _items(path)
    rows = _by_store(path)
    for ref, b in m["branches"].items():
        chain, sid = ref.split(":")
        base = cache / f"{chain}-{sid}-{b['day']}"
        if base.with_suffix(".tsv").exists():
            continue
        lines = []
        for code, _, price, uprice, var in rows.get(ref, []):
            name, qty, unit, weighted, manu = items[var]
            lines.append("\t".join([code, name, money(price), qty, unit, weighted, money(uprice), manu]))
        base.with_suffix(".tsv").write_text("\n".join(lines), encoding="utf-8")
        base.with_suffix(".date").write_text(b["day"], encoding="utf-8")
        base.with_suffix(".src").write_text(f"{b['file']}\t{b['check']} (restored from history)", encoding="utf-8")
    return len(m["branches"])


def rows_of(path):
    """{ref: sorted (code, dup, price, unit price, name, qty, unit, weighted, manufacturer)} - descriptions resolved,
    so two snapshots with different variant ids still compare equal when the data is the same."""
    items = _items(path)
    return {ref: sorted((c, d, p, u, *items[v]) for c, d, p, u, v in rs) for ref, rs in _by_store(path).items()}
