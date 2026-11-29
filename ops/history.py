"""Price history in Parquet + zstd: a full snapshot once a month and a small delta every day.

A *snapshot* is every published branch's price rows as of one day: for each branch, its newest accepted price file
up to 7 days old (the same rule the build uses). Rows are the normalized TSV columns, kept as text so a restore gives
back exactly what the build read. One row group per branch, so everything is processed one branch at a time and fits
in a small VM's memory.

A *delta* holds only what changed since the previous snapshot: rows added or changed (op "u") and rows gone (op "d"),
keyed by (branch, item code, n-th occurrence of that code in the file), plus the full branch table (file name, day).

    snapshot(cache, refs, day, path)          the published branches of `day`, from the per-branch TSV cache
    delta(prev, cur, path)                    what changed from snapshot prev to snapshot cur
    apply(base, deltas, path)                 base snapshot + deltas in order -> the snapshot of the last delta's day
    to_cache(path, cache)                     write a snapshot back as per-branch TSV files (restore / fallback)
    rows_of(path)                             {ref: sorted rows} - for comparing two snapshots
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "family"))
import integrity as I  # noqa: E402

NCOL = 8  # the TSV columns of fresh_prices.COLS
ROW = pa.schema([("chain", pa.string()), ("store", pa.string()), ("dup", pa.int16())]
                + [(f"c{i}", pa.string()) for i in range(NCOL)])
DELTA = pa.schema([("op", pa.string())] + list(ROW))
WRITE = {"compression": "zstd", "compression_level": 9, "use_dictionary": True}


def _tsv_rows(path):
    rows, seen = [], defaultdict(int)
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        p = line.rstrip("\r").split("\t")
        if not line.strip():
            continue
        p = (p + [""] * NCOL)[:NCOL]
        rows.append((seen[p[0]], *p))
        seen[p[0]] += 1
    return rows


def _table(chain, store, rows, op=None):
    cols = {"chain": [chain] * len(rows), "store": [store] * len(rows), "dup": [r[0] for r in rows]}
    for i in range(NCOL):
        cols[f"c{i}"] = [r[1 + i] for r in rows]
    if op is not None:
        cols = {"op": [op] * len(rows), **cols}
    return pa.table(cols, schema=DELTA if op is not None else ROW)


def snapshot(cache, refs, day, path):
    """refs: ["chain:store_id", ...]. Returns (branches, rows)."""
    cache, branches, n = Path(cache), {}, 0
    with pq.ParquetWriter(path, ROW, **WRITE) as w:
        for ref in sorted(set(refs)):
            chain, sid = ref.split(":")
            found = I.find_tsv(cache, chain, sid, day)
            if not found:
                continue
            tsv, fday = found
            src = tsv.with_suffix(".src")
            fname, check = (src.read_text(encoding="utf-8").split("\t") + [""])[:2] if src.exists() else ("", "")
            rows = _tsv_rows(tsv)
            if not rows:
                continue
            w.write_table(_table(chain, sid, rows))
            branches[ref] = {"rg": len(branches), "day": I.file_day(tsv, fday), "file": fname.strip(), "check": check.strip()}
            n += len(rows)
        w.add_key_value_metadata({"branches": json.dumps(branches), "day": day})
    return len(branches), n


def _meta(path):
    kv = pq.ParquetFile(path).metadata.metadata or {}
    return json.loads(kv[b"branches"]), kv[b"day"].decode()


def _branch_rows(pf, rg):
    t = pf.read_row_group(rg).to_pydict()
    return {(t["c0"][i], t["dup"][i]): tuple(t[f"c{k}"][i] for k in range(NCOL)) for i in range(len(t["dup"]))}


def delta(prev, cur, path):
    """Returns {"upserts": n, "deletes": n, "branches": n}."""
    pb, _ = _meta(prev)
    cb, day = _meta(cur)
    pp, cp = pq.ParquetFile(prev), pq.ParquetFile(cur)
    stats = {"upserts": 0, "deletes": 0, "branches": len(cb)}
    with pq.ParquetWriter(path, DELTA, **WRITE) as w:
        for ref, m in cb.items():
            chain, sid = ref.split(":")
            new = _branch_rows(cp, m["rg"])
            old = _branch_rows(pp, pb[ref]["rg"]) if ref in pb else {}
            up = [(k[1], *v) for k, v in new.items() if old.get(k) != v]
            dl = [(k[1], k[0], *[""] * (NCOL - 1)) for k in old if k not in new]
            if up:
                w.write_table(_table(chain, sid, up, "u"))
            if dl:
                w.write_table(_table(chain, sid, dl, "d"))
            stats["upserts"] += len(up)
            stats["deletes"] += len(dl)
        w.add_key_value_metadata({"branches": json.dumps({r: {k: v for k, v in m.items() if k != "rg"} for r, m in cb.items()}),
                                  "day": day, "base_day": _meta(prev)[1]})
    return stats


def apply(base, deltas, path):
    """base snapshot + delta files (in day order) -> snapshot at path. Returns (branches, rows)."""
    bb, _ = _meta(base)
    bp = pq.ParquetFile(base)
    changes, branches, day = defaultdict(list), {r: {k: v for k, v in m.items() if k != "rg"} for r, m in bb.items()}, None
    for d in deltas:  # deltas are small: keep their ops grouped by branch, in order
        t = pq.read_table(d).to_pydict()
        for i in range(len(t["op"])):
            changes[f"{t['chain'][i]}:{t['store'][i]}"].append((t["op"][i], (t["c0"][i], t["dup"][i]),
                                                                 tuple(t[f"c{k}"][i] for k in range(NCOL))))
        branches, day = _meta(d)
    n, out = 0, {}
    with pq.ParquetWriter(path, ROW, **WRITE) as w:
        for ref in sorted(branches):
            rows = _branch_rows(bp, bb[ref]["rg"]) if ref in bb else {}
            for op, key, vals in changes.get(ref, []):
                if op == "u":
                    rows[key] = vals
                else:
                    rows.pop(key, None)
            if not rows:
                continue
            chain, sid = ref.split(":")
            w.write_table(_table(chain, sid, [(k[1], *v) for k, v in rows.items()]))
            out[ref] = {**branches[ref], "rg": len(out)}
            n += len(rows)
        w.add_key_value_metadata({"branches": json.dumps(out), "day": day or _meta(base)[1]})
    return len(out), n


def to_cache(path, cache):
    """Write the snapshot as per-branch TSV/.date/.src files (they count as checked: they passed when first read)."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    branches, _ = _meta(path)
    pf = pq.ParquetFile(path)
    for ref, m in branches.items():
        chain, sid = ref.split(":")
        base = cache / f"{chain}-{sid}-{m['day']}"
        if base.with_suffix(".tsv").exists():
            continue
        rows = _branch_rows(pf, m["rg"])
        base.with_suffix(".tsv").write_text("\n".join("\t".join(v) for v in rows.values()), encoding="utf-8")
        base.with_suffix(".date").write_text(m["day"], encoding="utf-8")
        base.with_suffix(".src").write_text(f"{m['file']}\t{m['check']} (restored from history)",
                                            encoding="utf-8")
    return len(branches)


def rows_of(path):
    branches, _ = _meta(path)
    pf = pq.ParquetFile(path)
    return {ref: sorted(_branch_rows(pf, m["rg"]).items()) for ref, m in branches.items()}
