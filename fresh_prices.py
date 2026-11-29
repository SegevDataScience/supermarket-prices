"""Make sure every store's cached price TSV comes from the NEWEST PriceFull file the chain has
published, and record that file's real date.

usage: python fresh_prices.py chain:store_id chain:store_id ...

Why: prices.py (vendor) and extra_chains.py (ext) cache one TSV per *download day*, so a file
downloaded at 00:07 (still yesterday's prices) was reused all day even after the chain published
a newer one at 12:00, and the app showed it as today's. This helper reuses their own listing /
download / parsing code unchanged (same hosts, HTTPS with normal certificate checks, same
safe-name cache writes) and only adds: pick the newest file, compare it with the one cached,
re-download when it differs.

Writes only inside the cache folder, next to the TSV (same names as the two scripts use):
  <chain>-<id>-<TODAY>.tsv    prices (8 columns, as before)
  <chain>-<id>-<TODAY>.date   YYYYMMDD of the chain's file (what the app shows)
  <chain>-<id>-<TODAY>.src    "<chain's file name>\t<store check>"; rewritten on every check
                              (mtime = checked at). The file's own <StoreId> must match the store.
Output lines: "ok   chain:id  ..." / "FAIL chain:id  ..." (the format the app already parses).
A file that fails validation is reported as "FAIL chain:id  Rejected: <reason>" and never replaces good data.

Reading (robust to format changes): fields are found by TAG NAME, case-insensitive, at any depth, namespaces
ignored, through FIELD_ALIASES (a chain renaming a tag = one more alias here, no new parser). Validation:
REQUIRED fields in >= 90% of rows, >= 50% of codes look like barcodes (all 18 chains today: 88-100%), and not
over 50% fewer items than the previous file of the same branch (today: 2 of 1,264 branches, both broken files).
"""
import json
import re
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "ext"))
sys.path.insert(1, str(HERE / "vendor" / "il-supermarket-compare" / "skills" / "il-supermarket-compare" / "scripts"))
import chains as V  # noqa: E402  vendor: shufersal, carrefour, publishedprices users
import extra_chains as X  # noqa: E402  ext: the extra chains
sys.path.insert(2, str(HERE / "family"))
import integrity as I  # noqa: E402  family/integrity.py: the Carrefour branch-ID rule
import os  # noqa: E402

# Carrefour branch -> old inner id table (restored from / saved to the private data repo by ops/pipeline.py)
CARREFOUR_IDS = Path(os.environ.get("IL_CARREFOUR_IDS")
                     or Path(os.environ.get("IL_SUPERMARKET_WORK_DIR") or HERE / ".il-supermarket-work") / "carrefour_ids.json")


def carrefour_table():
    try:
        return json.loads(CARREFOUR_IDS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mappings": {}, "blocked": {}}


def save_carrefour_mapping(sid, entry):
    """A new mapping (passed the name rule): added with status "new"; the pipeline opens an issue to review it."""
    t = carrefour_table()
    t.setdefault("mappings", {})[str(int(sid))] = entry
    CARREFOUR_IDS.parent.mkdir(parents=True, exist_ok=True)
    tmp = CARREFOUR_IDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(CARREFOUR_IDS)


def carrefour_name(sid):
    """The branch's name in the newest Carrefour Stores file in the cache ("" if none)."""
    for p in sorted(X.CACHE.glob("stores-carrefour-*.json"), reverse=True):
        try:
            for s in json.loads(p.read_text(encoding="utf-8")):
                if str(s.get("store_id")).lstrip("0") == str(int(sid)):
                    return s.get("name", "")
            return ""
        except (OSError, ValueError):
            continue
    return ""

TODAY = X.TODAY
# ---------- reading a price file by tag name ----------
ITEM_TAGS = {"item", "product"}            # the record element (wrappers like <Items>/<Products> are skipped)
FIELD_ALIASES = {                          # our column -> the tag names chains use for it (first non-empty wins)
    "itemcode": ["itemcode", "barcode", "itembarcode", "productcode"],
    "itemname": ["itemname", "itemdescription", "manufactureritemdescription", "productname"],
    "itemprice": ["itemprice", "price", "productprice"],
    "quantity": ["quantity", "qty"],
    "unitofmeasure": ["unitofmeasure", "unitmeasure"],
    "bisweighted": ["bisweighted", "isweighted", "bweighted"],
    "unitofmeasureprice": ["unitofmeasureprice", "unitprice"],
    "manufacturername": ["manufacturername", "manufacturename", "manufacturer"],
}
COLS = list(FIELD_ALIASES)                 # the TSV's 8 columns, same order as the plugin's prices.py
REQUIRED_SHARE, BARCODE_SHARE, MAX_DROP, DROP_MIN_ROWS = 0.90, 0.50, 0.50, 200
BARCODE = re.compile(r"\d{8,13}")
PRICE = re.compile(r"\d+(?:\.\d+)?")


class Rejected(RuntimeError):
    """The file was read but doesn't look like a valid price file: keep the previous data."""


def tag(el):
    return el.tag.rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""


def read_items(root):
    """Every <Item>/<Product> record as {our column: value}, fields matched through FIELD_ALIASES."""
    rows = []
    for el in root.iter():
        if tag(el) not in ITEM_TAGS or not len(el):
            continue
        kids = {}
        for c in el:
            kids.setdefault(tag(c), (c.text or "").strip())
        if not any(a in kids for a in FIELD_ALIASES["itemcode"]):
            continue  # a wrapper element, not a product record
        row = {col: next((kids[a] for a in names if kids.get(a)), "") for col, names in FIELD_ALIASES.items()}
        row["priceupdatedate"] = kids.get("priceupdatedate", "")
        rows.append(row)
    return rows


def validate(rows, previous=0):
    """Raise Rejected when the file can't be trusted; else return a short note."""
    n = len(rows)
    if not n:
        raise Rejected("no <Item>/<Product> records (tag names changed?)")
    good = sum(1 for r in rows if r["itemcode"] and PRICE.fullmatch(r["itemprice"]))
    if good < REQUIRED_SHARE * n:
        raise Rejected(f"only {good} of {n} rows have a code and a numeric price (a field renamed?)")
    codes = sum(1 for r in rows if BARCODE.fullmatch(r["itemcode"]))
    if codes < BARCODE_SHARE * n:
        raise Rejected(f"only {codes} of {n} codes look like barcodes")
    if previous >= DROP_MIN_ROWS and n < (1 - MAX_DROP) * previous:
        raise Rejected(f"{n} items, the previous file had {previous} (over {MAX_DROP:.0%} fewer)")
    return f"{n} items valid"


def gtin_ok(code):
    """Check digit of an 8/12/13-digit barcode (GTIN). Other lengths: not checked (True)."""
    if len(code) not in (8, 12, 13) or not code.isdigit():
        return True
    d = [int(c) for c in code]
    body, check = d[:-1], d[-1]
    total = sum(v * (3 if i % 2 == 0 else 1) for i, v in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def unit_inconsistent(r):
    """itemprice vs unitofmeasureprice x quantity (where both exist): none of the usual bases fits -> True."""
    p, up, q = _num(r["itemprice"]), _num(r["unitofmeasureprice"]), _num(r["quantity"])
    if not p or not up or not q or p <= 0 or up <= 0 or q <= 0:
        return False
    ratio = p / up
    return not any(abs(ratio - base) <= 0.06 * base for base in (1, q, q / 100, q / 1000, q * 10, q / 10))


def audit_file(root, fname, rows):
    """Raw counts, the file's declared count and chain ids, duplicates, flags - and the rows to keep.
    Drop reasons: no_code, no_price, zero_price, dup_same, dup_older, dup_conflict."""
    raw = sum(1 for el in root.iter() if tag(el) in ITEM_TAGS and len(el))
    declared = None
    for el in root.iter():
        for k, v in el.attrib.items():
            if k.lower() in ("count", "itemscount", "itemcount") and str(v).isdigit():
                declared = int(v)
        if declared is None and tag(el) in ("itemscount", "itemcount", "count") and (el.text or "").strip().isdigit():
            declared = int(el.text.strip())
        if declared is not None:
            break
    first = lambda name: next(((el.text or "").strip() for el in root.iter() if tag(el) == name and (el.text or "").strip()), "")
    m = re.match(r"PriceFull(\d+)-", fname)
    drops, keep, by_code = {}, [], {}
    drop = lambda why, n=1: drops.__setitem__(why, drops.get(why, 0) + n)
    for r in rows:
        if not r["itemcode"]:
            drop("no_code"); continue
        p = _num(r["itemprice"])
        if p is None:
            drop("no_price"); continue
        if p <= 0:
            drop("zero_price"); continue
        by_code.setdefault(r["itemcode"], []).append(r)
    conflicts = []
    for code, rs in by_code.items():
        if len(rs) == 1:
            keep.append(rs[0]); continue
        prices = {_num(x["itemprice"]) for x in rs}
        if len(prices) == 1:
            keep.append(rs[0]); drop("dup_same", len(rs) - 1); continue
        dates = [x.get("priceupdatedate", "") for x in rs]
        if all(dates) and len(set(dates)) == len(dates):
            keep.append(max(rs, key=lambda x: x["priceupdatedate"])); drop("dup_older", len(rs) - 1); continue
        drop("dup_conflict", len(rs)); conflicts.append(code)  # different prices, can't tell which: not compared here
    a = {"file": fname, "raw": raw, "declared": declared, "parsed": len(rows), "written": len(keep), "drops": drops,
         "unexplained": raw - (raw - len(rows)) - len(keep) - sum(drops.values()) + 0,
         "not_records": raw - len(rows),  # <Item> elements without any code field (counted, reason: no_code_field)
         "chain_id_file": m.group(1) if m else "", "chain_id": first("chainid"), "subchain_id": first("subchainid"),
         "store_id": first("storeid"), "dup_conflicts": conflicts[:20],
         "bad_check_digit": sum(1 for r in keep if not gtin_ok(r["itemcode"])),
         "unit_inconsistent": sum(1 for r in keep if unit_inconsistent(r)),
         "unit_examples": [r["itemcode"] for r in keep if unit_inconsistent(r)][:5]}
    if a["not_records"]:
        a["drops"]["no_code_field"] = a["not_records"]
    a["unexplained"] = raw - len(keep) - sum(a["drops"].values())
    return keep, a


def check_chain(chain, a):
    """The file belongs to this chain: ChainId inside = ChainId in the file name = the ids this chain used before."""
    inside, named = a["chain_id"], a["chain_id_file"]
    if inside and named and inside.lstrip("0") != named.lstrip("0"):
        raise Rejected(f"ChainId {inside} inside the file, {named} in its name")
    known_file = X.CACHE / f"chainid-{chain}.json"
    known = set(json.loads(known_file.read_text(encoding="utf-8"))) if known_file.exists() else set()
    cid = (inside or named).lstrip("0")
    if cid and known and cid not in known:
        raise Rejected(f"ChainId {cid} is not {chain}'s ({', '.join(sorted(known))})")
    if cid and cid not in known:
        X.write_cache(known_file.name, json.dumps(sorted(known | {cid})))


def tsv_lines(rows):
    return ["\t".join(r[c].replace("\t", " ").replace("\n", " ") for c in COLS) for r in rows]


def previous_count(chain, sid, before=None):
    """Rows in the newest earlier TSV of this branch (validated when it was written), 0 if none."""
    before = before or TODAY
    older = sorted(p for p in X.CACHE.glob(f"{chain}-{sid}-*.tsv") if p.stem.rsplit("-", 1)[-1] < before)
    if not older:
        return 0
    with open(older[-1], encoding="utf-8") as f:
        return sum(1 for _ in f)
STAMP = re.compile(r"-(\d{8})-?(\d{4,6})?(?:\.|$)")
PRINT_LOCK = threading.Lock()


def stamp(name):
    """'PriceFull7290058140886-001-007-20261121-120031.gz' -> '20261121120031' (sortable)."""
    m = STAMP.search(name.rsplit("/", 1)[-1].split("?")[0])
    return (m.group(1) + (m.group(2) or "").ljust(6, "0")) if m else ""


CAR_FILE = re.compile(r"PriceFull\d+-\d+-(\d+)-\d{8}-\d+")


def newest(names):
    names = [n for n in names if stamp(n)]
    if not names:
        raise RuntimeError("no PriceFull file published (closed / Shabbat?)")
    return max(names, key=stamp)


def plugin_source(chain, sid):
    """(file name, download()) for a vendor chain, using the vendor's own listing code."""
    if chain == "shufersal":
        url = newest([u for u in V._shuf_links(2, sid) if "PriceFull" in u])
        return url.rsplit("/", 1)[-1].split("?")[0], lambda: V.requests.get(url, headers=V.UA, timeout=300).content
    if chain == "carrefour":
        path, names = V._car_index()
        # the branch is the 3rd field (PriceFull<chain>-<sub>-<branch>-<day>-<time>); "-001-" anywhere would also
        # match the sub-chain field. Re-issues during the day: the newest wins; two files at the same time: rejected.
        mine = [n for n in names if n.startswith("PriceFull") and (m := CAR_FILE.match(n)) and int(m.group(1)) == int(sid)]
        f = newest(mine)
        if sum(1 for n in mine if stamp(n) == stamp(f)) > 1:
            raise RuntimeError(f"two PriceFull files for branch {sid} at the same time ({stamp(f)})")
        return f, lambda: V.requests.get(f"{V.CAR}/{path}/{f}", headers=V.UA, timeout=300).content
    s = V._pp_session(chain)
    f = newest([n for n in V._pp_ls(s, "PriceFull") if f"-{int(sid):03d}-" in n])
    return f, lambda: s.get(V.PP + "/file/d/" + f, timeout=300).content


def ext_source(chain, sid):
    list_files, download = X.portal(chain)
    f = X.latest(list_files("pricefull", sid), X.PRICEFULL_FILE, sid)
    return f, lambda: download(f)


def refresh(chain, sid):
    base = f"{chain}-{sid}-{TODAY}"
    tsv, side, src = (X.CACHE / f"{base}.{ext}" for ext in ("tsv", "date", "src"))
    try:
        fname, fetch = (ext_source if chain in X.CHAINS else plugin_source)(chain, sid)
    except Exception as e:  # noqa: BLE001 - can't list: keep a cached file if there is one
        if tsv.exists():
            return f"cached  {tsv.name}  NOT VERIFIED ({type(e).__name__}: {str(e)[:120]})"
        raise
    if not X.SAFE_NAME.match(fname):
        raise RuntimeError(f"unsafe file name {fname!r}")
    day = stamp(fname)[:8]
    # .src = "<file name>\t<store check>"; a cached TSV counts only if it came from the same file
    # AND passed the store check (older .src files without the check are downloaded again).
    old = src.read_text(encoding="utf-8").strip().split("\t") if src.exists() else []
    if tsv.exists() and len(old) == 2 and old[0] == fname:
        X.write_cache(src.name, "\t".join(old))  # refresh the "checked at" time
        return f"cached  {tsv.name}  newest file {fname}  file date {day}  {old[1]}"
    content = fetch()
    root = X.parse_xml(content) if chain in X.CHAINS else V.parse_xml(content)
    # The prices must belong to THIS branch: the file's own <StoreId> has to match the one asked for
    # (the file name is only a listing label).
    inside = next(((el.text or "").strip() for el in root.iter() if el.tag.lower() == "storeid" and (el.text or "").strip()), "")
    mapped = ""
    if inside and inside.isdigit() and int(inside) != int(sid):
        if chain != "carrefour":
            raise RuntimeError(f"file {fname} is for store {int(inside)}, not {sid}")
        ok, note, new = I.carrefour_resolve(carrefour_table(), sid, inside, carrefour_name(sid), TODAY)
        if not ok:
            raise RuntimeError(f"file {fname}: {note}")
        if new:
            save_carrefour_mapping(sid, new)
        mapped = f" ({note})"
    items = read_items(root)
    note = validate(items, previous_count(chain, sid))  # Rejected: nothing is written, the old data stays
    kept, audit = audit_file(root, fname, items)
    if audit["declared"] is not None and audit["declared"] > audit["raw"]:
        raise Rejected(f"the file declares {audit['declared']} items but has {audit['raw']} (cut short?)")
    if audit["unexplained"]:
        raise Rejected(f"{audit['unexplained']} rows dropped without a reason")
    check_chain(chain, audit)
    audit.update(newest_on_portal=fname, processed=fname)  # we always take the newest listed file
    X.write_cache(f"{base}.audit", json.dumps(audit, ensure_ascii=False))
    rows = tsv_lines(kept)
    X.write_cache(tsv.name, "\n".join(rows))
    X.write_cache(side.name, day)
    check = f"store id in file {int(inside)}{mapped}" if inside.isdigit() else "no store id inside the file"
    X.write_cache(src.name, f"{fname}\t{check}")
    return f"{note}  {tsv.name}  newest file {fname}  file date {day}  {check}"


def run_chain(chain, sids):
    for sid in sids:  # one chain = one portal session, sequential
        try:
            if not sid.isdigit():
                raise RuntimeError("store id must be a number")
            if chain not in X.CHAINS and chain not in V.all_chain_keys():
                raise RuntimeError("unknown chain")
            line = f"ok   {chain}:{int(sid)}  {refresh(chain, str(int(sid)))}"
        except Exception as e:  # noqa: BLE001 - report and continue
            line = f"FAIL {chain}:{sid}  {type(e).__name__}: {str(e)[:200]}"
        with PRINT_LOCK:
            print(line, flush=True)


def main():
    by_chain = {}
    for t in sys.argv[1:][:40]:
        chain, _, sid = t.partition(":")
        by_chain.setdefault(chain, []).append(sid)
    threads = [threading.Thread(target=run_chain, args=item) for item in by_chain.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
