"""The Israel-only chains' sources for a daily run (Actions or VM): PC relay -> Kaggle mirror (gated) -> last good.

    merge(cache, work, day, store, log) -> report (written into health.json under "sources" by the pipeline)

1. PC relay of today/yesterday (release relay-YYYY-MM-DD: the original XML files, complete) for every chain it has.
2. Kaggle mirror (erlichsefi/israeli-supermarkets-2024, public, CC BY-NC-SA 3.0 IGO) for a KAGGLE_CHAINS chain only
   when (1) has nothing for it, and only if
   - the dataset version is <= 24 h old and each branch's file is from today or yesterday (freshness rule),
   - today's cross-check against our direct downloads (same source files) matches >= 99.5% on >= 500 pairs (accuracy),
   - every branch has a valid price on >= 98% of its rows, and >= 98% of the relay's rows for the same branch/day when
     we have them (completeness: Kaggle drops ~1/5 of prices - the item row stays, itemprice is empty).
   Untrusted input: CSV text only, our validation (StoreId/ChainId, Carrefour branch-ID table, duplicates), files
   tagged source=kaggle. HTTP 401/403/429 -> issue "Kaggle download blocked".
3. An older relay release (<= 7 days) / the last good snapshot already restored into the cache (<= 7 days, then the
   chain drops out with a notice). Kaggle-sourced leftovers never count as last good data. Mahsanei HaShuk: relay only.
"""
import csv
import json
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "family"))
import integrity as I  # noqa: E402
import history as H  # noqa: E402
import kaggle_check as KC  # noqa: E402

RELAY_CHAINS = ["carrefour", "victory", "mahsaniashuk", "hazihinam"]
KAGGLE_CHAINS = {"carrefour": "yaynotbitanandcarrefour/price_full_file_yayno_bitan_and_carrefour.csv",
                 "victory": "victorynewsource/price_full_file_victory_new_source.csv",
                 "hazihinam": "hazihinam/price_full_file_hazi_hinam.csv"}
KAGGLE_STORES = {"carrefour": "yaynotbitanandcarrefour/store_file_yayno_bitan_and_carrefour.csv"}
GATE_RATE, GATE_PAIRS, MAX_AGE_H, COMPLETE = 0.995, 500, 24, 0.98
CROSS_CHAINS = ["stopmarket", "tivtaam", "freshmarket", "doralon"]
COLS = ["itemcode", "itemname", "itemprice", "quantity", "unitofmeasure", "bisweighted", "unitofmeasureprice", "manufacturename"]
FILE_BRANCH = re.compile(r"PriceFull\d+-\d+-(\d+)-(\d{8})", re.I)
csv.field_size_limit(10_000_000)


class Blocked(Exception):
    pass


def kaggle_meta():
    url = f"https://www.kaggle.com/api/v1/datasets/view/{KC.DATASET}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "supermarket-prices"}), timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise Blocked(f"HTTP {e.code}")
        raise


def fetch(path, dest):
    url = f"https://www.kaggle.com/api/v1/datasets/download/{KC.DATASET}/{urllib.parse.quote(path, safe='')}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "supermarket-prices"}), timeout=900) as r, \
                open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise Blocked(f"HTTP {e.code} on {path}")
        raise


def import_chain(chain, csv_path, cache, day, table, names, ref_rows=None):
    """Kaggle rows -> per-branch TSV/.date/.src (source=kaggle) for files of today/yesterday. Returns counts.

    Completeness gate (Kaggle loses ~1/5 of prices: the item is there, itemprice is empty - checked against the relay's
    parse of the same branch-day files on 01.12.2026): per branch, rows with a valid price must be >= 98% of the file's
    own rows AND >= 98% of the relay's rows for the same branch and day (ref_rows {(sid, day): n}) when we have them.
    One branch below -> nothing of this chain is written today (counts["completeness"]["gate"] == "fail")."""
    yday = (datetime.strptime(day, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    per, meta, total, fname, inner, chainid = {}, {}, {}, "", "", ""
    with open(csv_path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("file_name") or "").strip():  # given on a file's first row only
                fname, inner, chainid = row["file_name"].strip(), (row.get("storeid") or "").strip(), (row.get("chainid") or "").strip()
            m = FILE_BRANCH.search(fname)
            if not m or m.group(2) not in (day, yday):
                continue
            sid = str(int(m.group(1)))
            # a branch re-issues files during the day: only its newest file counts (newest wins, as for direct downloads)
            if sid in meta and meta[sid][0] != fname:
                if fname < meta[sid][0]:
                    continue
                per[sid], total[sid] = [], 0
            meta[sid] = (fname, m.group(2), inner, chainid)
            total[sid] = total.get(sid, 0) + 1
            per.setdefault(sid, [])
            if re.fullmatch(r"\d+(\.\d+)?", (row.get("itemprice") or "").strip()):
                per[sid].append("\t".join((row.get(c) or "").replace("\t", " ").strip() for c in COLS))
    lost = sum(total[s] - len(per[s]) for s in per)
    counts = {"files": len(per), "accepted": 0, "rejected": {}, "dropped_rows": {"kaggle_non_numeric_price": lost} if lost else {}}
    ratio, refd = {}, 0
    for sid, lines in per.items():
        ref = (ref_rows or {}).get((sid, meta[sid][1]))
        refd += bool(ref)
        ratio[sid] = min(len(lines) / total[sid] if total[sid] else 0.0, len(lines) / ref if ref else 1.0)
    low = sorted(ratio, key=ratio.get)
    gate = "pass" if per and ratio[low[0]] >= COMPLETE else "fail"
    counts["completeness"] = {"gate": gate, "branches": len(ratio), "below": sum(r < COMPLETE for r in ratio.values()),
                              "with_relay_reference": refd, "min": round(ratio[low[0]], 4) if low else None,
                              "lowest": {s: round(ratio[s], 4) for s in low[:5]}}
    if gate != "pass":
        return counts
    for sid, lines in per.items():
        fname, fday, inner, chainid = meta[sid]
        why, mapped = None, ""
        if inner.isdigit() and int(inner) != int(sid):
            ok, note, new = I.carrefour_resolve(table, sid, inner, names.get(sid, ""), day) if chain == "carrefour" else (False, "store id differs", None)
            if ok and new:  # a mapping never seen before: into the table as "new" -> saved + review issue (never silent)
                table.setdefault("mappings", {})[sid] = new
                counts.setdefault("new_mappings", []).append(f"{sid} -> {new['inner']}: {new['evidence']}")
            why = None if ok else note
            mapped = f" ({note})" if ok else ""
        if why is None and len(set(line.split("\t", 1)[0] for line in lines)) < len(lines) * 0.5:
            why = "mostly duplicated item codes"
        if why:
            counts["rejected"][why[:60]] = counts["rejected"].get(why[:60], 0) + 1
            continue
        base = Path(cache) / f"{chain}-{sid}-{day}"
        base.with_suffix(".tsv").write_text("\n".join(lines), encoding="utf-8")
        base.with_suffix(".date").write_text(fday, encoding="utf-8")
        base.with_suffix(".src").write_text(f"{fname}\tstore id in file {int(inner) if inner.isdigit() else sid}{mapped} source=kaggle"
                                            f" chainid={chainid}", encoding="utf-8")
        counts["accepted"] += 1
    return counts


def cross_check(cache, day, tmp):
    """Today's accuracy check: Kaggle vs our direct download, same source files. -> (rate, pairs, details)."""
    # runs before today's downloads: yesterday's Kaggle version vs our own direct files of yesterday (restored)
    # matched by exact source file name, so any of our recent direct files count: the current and the previous Kaggle
    # version are compared with every direct file in the cache (restored snapshot = our last direct downloads)
    meta = kaggle_meta()
    cur = meta.get("currentVersionNumber")
    res = [KC.check(c, v, "*", cache, tmp) for v in (cur, cur - 1) for c in CROSS_CHAINS]
    version = cur
    pairs, matches = sum(r["pairs"] for r in res), sum(r["matches"] for r in res)
    return (matches / pairs if pairs else 0.0), pairs, {"version": version, "chains": [{k: r.get(k) for k in
            ("chain", "same_files", "pairs", "rate", "error", "examples")} for r in res]}


def newest_relay(store, day, tmp, max_back=7):
    """The newest relay release <= max_back days old, unpacked -> (tag, age_days, folder) or (None, None, None)."""
    for back in range(0, max_back + 1):
        d = (datetime.strptime(day, "%Y%m%d") - timedelta(days=back)).strftime("%Y%m%d")
        tag = f"relay-{d[:4]}-{d[4:6]}-{d[6:]}"
        Path(tmp).mkdir(parents=True, exist_ok=True)
        snap = Path(tmp) / f"relay-{d}.parquet"
        if store.get_asset(tag, snap.name, snap) and store.get_asset(tag, H.items_path(snap).name, H.items_path(snap)):
            folder = Path(tmp) / f"relay-{d}"
            H.to_cache(snap, folder)
            return tag, back, folder
    return None, None, None


def take_relay(folder, cache, chains, overwrite):
    """Copy the relay's branch files of `chains` into the cache -> {chain: branches}."""
    n = {}
    for f in Path(folder).glob("*.tsv"):
        chain = f.stem.split("-")[0]
        if chain in chains and (overwrite or not (cache / f.name).exists()):
            for ext in (".tsv", ".date", ".src"):
                (cache / f.with_suffix(ext).name).write_bytes(f.with_suffix(ext).read_bytes())
            n[chain] = n.get(chain, 0) + 1
    return n


def fill_gaps(folder, cache, chains):
    """Copy an (older) relay release's branch files of `chains` only where the cache has nothing as new for that
    branch -> {chain: branches}. A branch that skips a day keeps its last original file (<= 7 days)."""
    n, have = {}, {}
    for f in Path(cache).glob("*.tsv"):
        parts = f.stem.split("-")
        if len(parts) >= 3:
            have[(parts[0], parts[1])] = max(have.get((parts[0], parts[1]), ""), parts[2])
    for f in Path(folder).glob("*.tsv"):
        chain, sid, d = f.stem.split("-")[:3]
        if chain in chains and have.get((chain, sid), "") < d:
            for ext in (".tsv", ".date", ".src"):
                (Path(cache) / f.with_suffix(ext).name).write_bytes(f.with_suffix(ext).read_bytes())
            have[(chain, sid)] = d
            n[chain] = n.get(chain, 0) + 1
    return n


def drop_kaggle_leftovers(cache, chains):
    """Earlier days' Kaggle-sourced branch files (restored from history) of chains Kaggle does not supply today: they
    failed completeness, so they are not "last good data". -> files removed."""
    n = 0
    for src in Path(cache).glob("*.src"):
        if src.stem.split("-")[0] in chains and I.source_of(src.read_text(encoding="utf-8", errors="replace")) == "kaggle":
            for ext in (".tsv", ".date", ".src"):
                src.with_suffix(ext).unlink(missing_ok=True)
            n += 1
    return n


def merge(cache, work, day, store, log, issues):
    """Source priority per Israel-only chain (decided 01.12.2026, Kaggle loses ~1/5 of prices):
    (a) the PC relay of today/yesterday (original files, complete) -> (b) Kaggle, only if (a) is missing for the chain
    AND it passes the accuracy gate and the completeness gate -> (c) an older relay / last good data <= 7 days ->
    (d) excluded with a notice. Mahsanei HaShuk is relay-only (not in KAGGLE_CHAINS)."""
    cache, rep = Path(cache), {"kaggle": {}, "relay": {}, "used": {}, "priority": "relay(today/yesterday) > kaggle(gated) > last good"}
    table = json.loads((Path(work) / "carrefour_ids.json").read_text(encoding="utf-8")) if (Path(work) / "carrefour_ids.json").exists() else {}
    have = set()
    with tempfile.TemporaryDirectory() as tmp:
        tag, age_d, folder = None, None, None
        try:
            tag, age_d, folder = newest_relay(store, day, tmp)
        except Exception as e:  # noqa: BLE001 - relay trouble never fails the run
            rep["relay"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        ref_rows = {}  # (chain, sid, day) -> rows: the completeness reference for Kaggle
        if folder:
            for f in folder.glob("*.tsv"):
                chain, sid, d = f.stem.split("-")[:3]
                ref_rows[(chain, sid, d)] = sum(1 for _ in f.open(encoding="utf-8"))
            rep["relay"] = {"release": tag, "age_days": age_d, "branches": {}}
            if age_d <= 1:  # (a)
                got = take_relay(folder, cache, RELAY_CHAINS, overwrite=True)
                rep["relay"]["branches"] = got
                for chain in got:
                    have.add(chain)
                    rep["used"][chain] = f"pc-relay {tag[6:]}"
        need = [c for c in KAGGLE_CHAINS if c not in have]
        if not need:
            rep["kaggle"] = {"skipped": "the PC relay of today/yesterday supplied every Kaggle chain"}
        else:  # (b)
            try:
                meta = kaggle_meta()
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(meta["lastUpdated"].replace("Z", "+00:00"))).total_seconds() / 3600
                rate, pairs, det = cross_check(cache, day, tmp)
                rep["kaggle"] = {"for": need, "version": meta.get("currentVersionNumber"), "age_h": round(age, 1),
                                 "cross_check_rate": round(rate, 5), "cross_check_pairs": pairs, "details": det}
                gate = age <= MAX_AGE_H and pairs >= GATE_PAIRS and rate >= GATE_RATE
                rep["kaggle"]["gate"] = "pass" if gate else "fail"
                issues.set("Kaggle download blocked", False, "Kaggle downloads work again.")
                if pairs >= GATE_PAIRS and rate < GATE_RATE:
                    issues.set("Kaggle mirror mismatch", True, f"{day}: match {rate:.4%} on {pairs} pairs (< 99.5%). Examples: "
                               + json.dumps([e for c in det["chains"] for e in (c.get("examples") or [])][:5], ensure_ascii=False))
                elif gate:
                    issues.set("Kaggle mirror mismatch", False, f"{day}: match {rate:.4%} on {pairs} pairs.")
                if gate:
                    names = {}
                    for chain, path in KAGGLE_STORES.items():
                        if chain not in need:
                            continue
                        fetch(path, Path(tmp) / "s.csv")
                        sid = ""
                        for row in csv.DictReader(open(Path(tmp) / "s.csv", encoding="utf-8", newline="")):
                            if (row.get("storeid") or "").strip():
                                sid = str(int(row["storeid"]))
                            names[sid] = row.get("storename") or names.get(sid, "")
                    for chain in need:
                        fetch(KAGGLE_CHAINS[chain], Path(tmp) / "k.csv")
                        refs = {(s, d): n for (c, s, d), n in ref_rows.items() if c == chain}
                        c = import_chain(chain, Path(tmp) / "k.csv", cache, day, table, names if chain == "carrefour" else {}, refs)
                        rep["kaggle"][chain] = c
                        if c.get("new_mappings"):
                            (Path(work) / "carrefour_ids.json").write_text(json.dumps(table, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
                        log(f"kaggle {chain}: {c['files']} files, completeness {c['completeness']['gate']} (min {c['completeness']['min']}),"
                            f" {c['accepted']} accepted, rejected: {c['rejected'] or 'none'}, dropped rows: {c['dropped_rows'] or 'none'}")
                        if c["accepted"]:
                            have.add(chain)
                            rep["used"][chain] = "kaggle"
                        (Path(tmp) / "k.csv").unlink()
                log(f"kaggle: gate {rep['kaggle']['gate']} (age {age:.1f} h, match {rate:.4%} on {pairs} pairs), used for {sorted(c for c in need if c in have)}")
            except Blocked as e:
                rep["kaggle"]["error"] = str(e)
                issues.set("Kaggle download blocked", True, f"{day}: {e}. Falling back to the PC relay / last good data.")
            except Exception as e:  # noqa: BLE001 - any Kaggle trouble: fall back, never fail the run
                rep["kaggle"]["error"] = f"{type(e).__name__}: {e}"[:300]
        # (c) an older relay release for whatever is still missing; never Kaggle leftovers as "last good"
        rest = [c for c in RELAY_CHAINS if c not in have]
        rep["kaggle_leftovers_removed"] = drop_kaggle_leftovers(cache, [c for c in KAGGLE_CHAINS if rep["used"].get(c) != "kaggle"])
        if folder and age_d > 1 and rest:
            got = take_relay(folder, cache, rest, overwrite=False)
            rep["relay"]["branches"] = got
            for chain in got:
                rep["used"][chain] = f"pc-relay {tag[6:]} ({age_d} days old)"
        # branches missing from the newest release (e.g. a branch that hasn't published today): their newest original
        # file from an older relay release <= 7 days (never Kaggle leftovers)
        if folder:
            gaps = {}
            for back in range(age_d + 1, 8):
                try:
                    t2, a2, f2 = newest_relay(store, (datetime.strptime(day, "%Y%m%d") - timedelta(days=back)).strftime("%Y%m%d"),
                                              Path(tmp) / f"old{back}", max_back=0)
                except Exception:  # noqa: BLE001
                    f2 = None
                if f2:
                    for c, k in fill_gaps(f2, cache, [c for c in RELAY_CHAINS if rep["used"].get(c) != "kaggle"]).items():
                        gaps[c] = gaps.get(c, 0) + k
            rep["relay"]["older_releases_filled"] = gaps
        if not folder and "error" not in rep["relay"]:
            rep["relay"] = {"release": None, "note": "no relay release in the last 7 days"}
    for c in RELAY_CHAINS:
        rep["used"].setdefault(c, "last good data (<= 7 days) or excluded")
    return rep
