"""Data-integrity controls for the family page build (family/build_regions.py).

Every control writes its result into health.json; the ones marked fatal stop the build before the new data is
swapped in, so the site keeps the last good data. No AI, no network here (the canary in canary.py downloads).

  product_key       the product a price row belongs to (barcode; a chain's internal code; generic produce codes
                    split by unit: a per-kg price is never compared with a per-unit/pack price)
  read_tsv          a branch's rows with a reason for every row it drops (row funnel, build side)
  outliers          products whose chain medians differ > 3x AND by > 5 NIS ("מחיר חריג – כדאי לוודא")
  name_mismatches   the same barcode with very different names in different chains (for review)
  tidy_cache        gzip raw cache files older than 30 days in place (never deletes price data)
  carrefour_*       Carrefour files whose inner <StoreId> is an old branch code: accepted only with evidence
"""
import gzip
import json
import re
import shutil
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

GENERIC = re.compile(r"^7290000\d{6}$")  # chain-agnostic produce / meat / deli codes
NON_WEIGHT_UNIT = re.compile(r"יח|ליטר|מ\"?ל|מיליליטר|liter|ml\b|unit", re.I)
OUTLIER_RATIO, OUTLIER_NIS = 3.0, 5.0
FALLBACK_DAYS = 7     # a branch whose newest file failed may use its last good file up to this old
STALE_DAYS = 3        # a chain whose newest prices are older than this (vs the newest chain) is "stale"
GZIP_AFTER_DAYS = 30  # raw cache files older than this are gzipped in place


def product_key(chain, row):
    """row = the TSV columns (itemcode, itemname, itemprice, quantity, unitofmeasure, bisweighted, ...)."""
    code = row[0].strip()
    if not (code.isdigit() and len(code) >= 8):
        return f"{chain}:{code}"  # a chain's internal code: compared by name, never across chains by code
    if GENERIC.match(code):
        weighed = row[5].strip() == "1"
        if not weighed or NON_WEIGHT_UNIT.search(row[4] or ""):
            return code + "~u"  # sold per unit / pack: not the same product as the per-kg price of this code
    return code


def read_tsv(path):
    """(rows, drops): rows with 8+ columns and a positive numeric price; drops = {reason: count}."""
    rows, drops = [], {}
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f.read().splitlines():
            p = line.split("\t")
            if len(p) < 8:
                drops["short_row"] = drops.get("short_row", 0) + 1
                continue
            try:
                p[2] = float(p[2])
            except ValueError:
                drops["bad_price"] = drops.get("bad_price", 0) + 1
                continue
            if p[2] <= 0:
                drops["zero_price"] = drops.get("zero_price", 0) + 1
                continue
            rows.append(p)
    return rows, drops


def find_tsv(cache, chain, sid, day, max_age=FALLBACK_DAYS):
    """(path, file_day) of the branch's TSV for `day`, else its newest one up to max_age days older that passed the
    store check when it was written; None if there is none."""
    exact = cache / f"{chain}-{sid}-{day}.tsv"
    if exact.exists():
        return exact, day
    oldest = (datetime.strptime(day, "%Y%m%d") - timedelta(days=max_age)).strftime("%Y%m%d")
    best = None
    for p in cache.glob(f"{chain}-{sid}-*.tsv"):
        d = p.stem.rsplit("-", 1)[-1]
        src = p.with_suffix(".src")
        if oldest <= d < day and src.exists() and "store id in file" in src.read_text(encoding="utf-8") and (not best or d > best[1]):
            best = (p, d)
    return best


# ---------------- where a branch's prices came from ----------------
# Every price file carries its source in its .src marker: "direct" (our own download from the chain's portal),
# "pc-relay" (the PC relay, ops/relay.py) or "kaggle" (the Kaggle mirror). The build tags each branch with it, and
# IL_SOURCES_OFF (e.g. "kaggle") removes a source's data with one switch.
SOURCES = ("direct", "pc-relay", "kaggle")


def source_of(src_text):
    t = (src_text or "").lower()
    return "kaggle" if "source=kaggle" in t else "pc-relay" if "source=pc-relay" in t else "direct"


def sources_off():
    import os
    return {s.strip() for s in os.environ.get("IL_SOURCES_OFF", "").split(",") if s.strip() in SOURCES}


def file_day(tsv, default):
    side = tsv.with_suffix(".date")
    return side.read_text(encoding="utf-8").strip() if side.exists() else default


def dedupe(rows):
    """One price per product per branch. Same price twice: keep one. Different prices: the product is left out of
    this branch (can't tell which is right). Returns (rows, {reason: count}, [conflicting product indices])."""
    by = defaultdict(list)
    for pi, price in rows:
        by[pi].append(price)
    out, drops, conflicts = [], {}, []
    for pi, ps in by.items():
        if len(set(ps)) == 1:
            out.append([pi, ps[0]])
            if len(ps) > 1:
                drops["dup_same"] = drops.get("dup_same", 0) + len(ps) - 1
        else:
            drops["dup_conflict"] = drops.get("dup_conflict", 0) + len(ps)
            conflicts.append(pi)
    return out, drops, conflicts


def chain_medians(products, stores, price_rows):
    by = defaultdict(lambda: defaultdict(list))
    for i, rows in enumerate(price_rows):
        chain = stores[i]["ref"].split(":")[0]
        for pi, price in rows:
            by[pi][chain].append(price)
    return {pi: {c: statistics.median(v) for c, v in ch.items()} for pi, ch in by.items()}


def outliers(products, medians):
    """Products sold in 2+ chains whose chain medians differ > 3x and by > 5 NIS: {pi: (low, high)}."""
    out = {}
    for pi, med in medians.items():
        if len(med) < 2 or ":" in str(products[pi][0]):
            continue
        lo, hi = min(med.values()), max(med.values())
        if lo > 0 and hi > OUTLIER_RATIO * lo and hi - lo > OUTLIER_NIS:
            out[pi] = (round(lo, 2), round(hi, 2))
    return out


def _grams(name):
    """Character trigrams of the letters only (abbreviations like "נילון נצמד30" still share most of them)."""
    t = re.sub(r"[^א-תa-z]", "", name.lower().replace("ך", "כ").replace("ם", "מ").replace("ן", "נ").replace("ף", "פ").replace("ץ", "צ"))
    return {t[i:i + 3] for i in range(len(t) - 2)}


def name_mismatches(products, names_by_chain, limit=20, threshold=0.15):
    """Same barcode, a chain whose name shares almost nothing with the agreed (display) name - e.g. Carrefour using
    eggplant's produce code for forest mushrooms. Returns (count of such products, the worst cases)."""
    cases = []
    for pi, by_chain in names_by_chain.items():
        if len(by_chain) < 2 or ":" in str(products[pi][0]):
            continue
        ref = _grams(products[pi][1])
        if not ref:
            continue
        odd = {}
        for c, n in by_chain.items():
            g = _grams(n)
            sim = len(g & ref) / len(g | ref) if g else 1.0
            if sim < threshold:
                odd[c] = (round(sim, 2), n)
        if odd:
            cases.append((min(v[0] for v in odd.values()), products[pi][0], products[pi][1], odd))
    # packaged barcodes are unique (GS1) - different wording there is normal; generic produce codes are reused by
    # chains for different produce, so those are the cases to review
    generic = sorted((c for c in cases if GENERIC.match(str(c[1]).split("~")[0])), key=lambda x: x[0])
    return len(cases), len(generic), [{"code": str(k), "name": nm, "different_in": {c: n for c, (sim, n) in odd.items()}}
                                      for _, k, nm, odd in generic[:limit]]


def tidy_cache(cache, keep_days, now=None, log=print):
    """gzip raw cache files (tsv/date/src/audit/json with a date in the name) older than GZIP_AFTER_DAYS, in place:
    the data stays, readable with gzip. Never touches the days in keep_days (current / last good build)."""
    now = now or datetime.now()
    limit = (now - timedelta(days=GZIP_AFTER_DAYS)).strftime("%Y%m%d")
    files, saved = 0, 0
    for p in cache.iterdir():
        m = re.search(r"-(\d{8})\.(tsv|date|src|audit|json)$", p.name)
        if not m or m.group(1) >= limit or m.group(1) in keep_days:
            continue
        gz = p.with_name(p.name + ".gz")
        before = p.stat().st_size
        with open(p, "rb") as src, gzip.open(gz, "wb", compresslevel=9) as dst:
            shutil.copyfileobj(src, dst)
        with gzip.open(gz, "rb") as check, open(p, "rb") as orig:  # verify before removing the plain copy
            if check.read() != orig.read():
                gz.unlink()
                continue
        saved += before - gz.stat().st_size
        p.unlink()
        files += 1
    log(f"cache: gzipped {files} files older than {GZIP_AFTER_DAYS} days, saved {saved / 1e6:.1f} MB")
    return files, round(saved / 1e6, 1)


class Controls:
    """The run's checks: each {id, ok, value, threshold, fatal}. fatal and not ok -> the build stops before the swap."""
    def __init__(self):
        self.items = []

    def add(self, cid, ok, value, threshold, fatal, note=""):
        self.items.append({"id": cid, "ok": bool(ok), "value": value, "threshold": threshold, "fatal": fatal, "note": note})

    def failed(self):
        return [c for c in self.items if c["fatal"] and not c["ok"]]


# ---------------- Carrefour: the old branch code inside the price file ----------------
# About half of Carrefour's PriceFull files carry an old branch code as <StoreId> (file "...-402-..." says 109).
# The Stores file shows that code inside the branch's own name: branch 402 is "... (1090)" -> 109 + one digit.
# A file whose inner id differs from the branch asked for is accepted only when
#   (1) the mapping table (kept in the private data repo) has exactly this branch -> inner id, or
#   (2) the mapping is new AND the name rule holds: then it is added with status "new" and an issue asks for review;
# never when the table blocks it or already maps the branch to another id. Inner ids are reused (117 is branch 117's
# id AND branch 407's old code): files sharing one are compared by content (carrefour_shared_inner).
def carrefour_name_ok(name, inner):
    return re.search(r"\(%d\d\)" % int(inner), name or "") is not None


def carrefour_resolve(table, sid, inner, name, today):
    """(accepted, note, new_entry or None). table = {"mappings": {sid: {...}}, "blocked": {sid: inner}}."""
    sid, inner = str(int(sid)), int(inner)
    if table.get("blocked", {}).get(sid) == inner:
        return False, f"blocked mapping {sid} -> {inner}", None
    known = table.get("mappings", {}).get(sid)
    if known:
        if known["inner"] == inner:
            return True, f"known mapping {sid} -> {inner}", None
        return False, f"mapping changed: the table has {sid} -> {known['inner']}, the file says {inner}", None
    if carrefour_name_ok(name, inner):
        return True, f"NEW mapping {sid} -> {inner}", {"inner": inner, "evidence": name, "first_seen": today, "status": "new"}
    return False, f"file is for store {inner}, not {sid} (no name evidence)", None


INNER = re.compile(r"store id in file (\d+)")
SAME_CONTENT = 0.98  # two files sharing an inner id with >= 98% the same (code, price) rows: one is a copy


def _price_rows(tsv):
    rows, _ = read_tsv(tsv)
    return {(r[0].strip(), round(r[2], 2)) for r in rows}


def similarity(a, b):
    return len(a & b) / max(len(a), len(b), 1)


def _reject(cache, sid, day, why):
    """The TSV is renamed *.tsv-rejected (nothing deleted); the branch may fall back to its last good file."""
    base = Path(cache) / f"carrefour-{sid}-{day}"
    if base.with_suffix(".tsv").exists():
        base.with_suffix(".tsv").replace(base.with_name(base.name + ".tsv-rejected"))
    src = base.with_suffix(".src")
    src.write_text(f"REJECTED: {why}	" + src.read_text(encoding="utf-8").replace("store id in file", "inner id"), encoding="utf-8")


def carrefour_shared_inner(cache, day):
    """Carrefour files of `day`, checked across branches:
      a1. one destination per file: the same source file used for two branches -> both rejected
      a2. inner ids are reused (117 = branch 117's id AND branch 407's old code), so a shared inner id is compared by
          content (normalized item code + price rows): >= 98% the same -> the old-code file is a copy and is rejected
          (the direct match stays); clearly different -> both kept. No direct match and two copies -> both rejected.
    Returns {"same_file": {...}, "pairs": [{inner, branches, similarity, verdict}], "rejected": [sids]}."""
    srcs = {}
    for src in Path(cache).glob(f"carrefour-*-{day}.src"):
        sid, text = src.stem.split("-")[1], src.read_text(encoding="utf-8")
        m = INNER.search(text)
        if m and src.with_suffix(".tsv").exists():
            srcs[sid] = (text.split("	")[0].strip(), int(m.group(1)))
    report, rejected = {"same_file": {}, "pairs": [], "rejected": []}, set()
    by_file = defaultdict(list)
    for sid, (fname, _) in srcs.items():
        by_file[fname].append(sid)
    for fname, sids in by_file.items():
        if len(sids) > 1:
            report["same_file"][fname] = sorted(sids, key=int)
            rejected |= set(sids)
    by_inner = defaultdict(list)
    for sid, (_, inner) in srcs.items():
        if sid not in rejected:
            by_inner[inner].append(sid)
    for inner, sids in sorted(by_inner.items()):
        if len(sids) < 2:
            continue
        rows = {s: _price_rows(Path(cache) / f"carrefour-{s}-{day}.tsv") for s in sids}
        direct = str(inner) if str(inner) in sids else None
        others = [s for s in sids if s != direct]
        if direct:
            for s in others:
                sim = round(similarity(rows[direct], rows[s]), 4)
                copy = sim >= SAME_CONTENT
                report["pairs"].append({"inner": inner, "branches": [direct, s], "similarity": sim,
                                        "verdict": "copy: old-code file rejected" if copy else "different: both kept"})
                if copy:
                    rejected.add(s)
        else:
            for i, a in enumerate(others):
                for b in others[i + 1:]:
                    sim = round(similarity(rows[a], rows[b]), 4)
                    copy = sim >= SAME_CONTENT
                    report["pairs"].append({"inner": inner, "branches": [a, b], "similarity": sim,
                                            "verdict": "copies, no direct match: both rejected" if copy else "different: both kept"})
                    if copy:
                        rejected |= {a, b}
    for sid in sorted(rejected, key=int):
        why = next((f"file {f} also used for branch(es) {', '.join(x for x in s if x != sid)}"
                    for f, s in report["same_file"].items() if sid in s), None) or             f"a copy of another branch's file (inner id {srcs[sid][1]}, >= {SAME_CONTENT:.0%} the same rows)"
        _reject(cache, sid, day, why)
    report["rejected"] = sorted(rejected, key=int)
    return report


KAGGLE_CREDIT = ('<li class=kcredit><b>מקור חלק מהמחירים היום:</b> המאגר '
                 '<a href="https://www.kaggle.com/datasets/erlichsefi/israeli-supermarkets-2024" rel="noopener">'
                 'israeli-supermarkets-2024</a> של erlichsefi ב-Kaggle, ברישיון '
                 '<a href="https://creativecommons.org/licenses/by-nc-sa/3.0/igo/" rel="noopener license">CC BY-NC-SA 3.0 IGO</a>;'
                 ' המחירים מהמאגר הזה מוצעים כאן באותו רישיון.</li>')


def kaggle_credit(stores):
    """The Kaggle credit line (CC BY-NC-SA) - only when the published data has a Kaggle-sourced branch (build source
    tag "src"); otherwise "" (no source / credit text on the site at all). stores = site/data/stores.json "stores"."""
    return KAGGLE_CREDIT if any((s or {}).get("src") == "kaggle" for s in stores or []) else ""


def israel_today():
    """Today's date in Israel (YYYYMMDD) - the chains publish by the Israeli calendar."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Jerusalem")
    except Exception:  # noqa: BLE001 - no time-zone data (e.g. Windows without tzdata): Israel standard time
        tz = timezone(timedelta(hours=2))
    return datetime.now(tz).strftime("%Y%m%d")


def freshness_notice(health, max_days=FALLBACK_DAYS, today=None):
    """The notice every visitor sees - only when something is really out of date:
    line 1 - chains whose newest prices are older than YESTERDAY (Israel date; yesterday's prices are normal, chains
    publish once a day), each with its last date - and only when the chains are not all on the same date (then the
    page's own date says it all); line 2 - chains left out of the comparison (no current prices, or older than
    max_days). [] otherwise. Says nothing about where or how the data was fetched."""
    today = today or israel_today()
    ref = datetime.strptime(today, "%Y%m%d")
    yesterday = (ref - timedelta(days=1)).strftime("%Y%m%d")
    current, excluded = [], []
    for c in (health.get("chains") or {}).values():
        if not c.get("expected"):
            continue
        name, newest = c.get("name") or "", c.get("newest")
        if not c.get("stores") or not newest or (ref - datetime.strptime(newest, "%Y%m%d")).days > max_days:
            excluded.append(name)
        else:
            current.append((name, newest))
    stale = []
    if len({d for _, d in current}) > 1:
        for name, newest in current:
            if newest < yesterday:
                stale.append(f"{name} ({'עודכן לאחרונה ' if not stale else ''}{newest[6:8]}.{newest[4:6]})")
    lines = []
    if stale:
        lines.append(f"מחירי חלק מהרשתות לא עודכנו היום: {', '.join(stale)}. ייתכן שההשוואה מולן אינה מדויקת.")
    if excluded:
        lines.append(f"לא נכללו בהשוואה: {', '.join(excluded)}.")
    return lines
