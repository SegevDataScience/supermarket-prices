"""The Israel-only chains' sources for a daily run (Actions or VM): Kaggle mirror (gated) -> PC relay -> last good.

    merge(cache, work, day, store, log) -> report (written into health.json under "sources" by the pipeline)

1. Kaggle mirror (erlichsefi/israeli-supermarkets-2024, public, CC BY-NC-SA 3.0 IGO) for KAGGLE_CHAINS, used only if
   - the dataset version is <= 24 h old and each branch's file is from today or yesterday (freshness rule), and
   - today's cross-check against our direct downloads (same source files) matches >= 99.5% on >= 500 pairs.
   Untrusted input: CSV text only, our validation (StoreId/ChainId, Carrefour branch-ID table, duplicates, row drop vs
   the branch's previous file), files tagged source=kaggle. HTTP 401/403/429 -> issue "Kaggle download blocked".
2. PC relay (release relay-YYYY-MM-DD, newest <= 7 days): every chain Kaggle did not supply (always Mahsanei HaShuk).
3. Last good data: the snapshot already restored into the cache (<= 7 days, then the chain drops out with a notice).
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
GATE_RATE, GATE_PAIRS, MAX_AGE_H = 0.995, 500, 24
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


def import_chain(chain, csv_path, cache, day, table, names):
    """Kaggle rows -> per-branch TSV/.date/.src (source=kaggle) for files of today/yesterday. Returns counts."""
    yday = (datetime.strptime(day, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    per, meta, fname, inner, chainid, dropped = {}, {}, "", "", "", {}
    with open(csv_path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("file_name") or "").strip():  # given on a file's first row only
                fname, inner, chainid = row["file_name"].strip(), (row.get("storeid") or "").strip(), (row.get("chainid") or "").strip()
            m = FILE_BRANCH.search(fname)
            if not m or m.group(2) not in (day, yday):
                continue
            sid = str(int(m.group(1)))
            if not re.fullmatch(r"\d+(\.\d+)?", (row.get("itemprice") or "").strip()):
                dropped["kaggle_non_numeric_price"] = dropped.get("kaggle_non_numeric_price", 0) + 1  # row funnel: counted
                continue
            # a branch re-issues files during the day: only its newest file counts (newest wins, as for direct downloads)
            if sid in meta and meta[sid][0] != fname:
                if fname < meta[sid][0]:
                    continue
                per[sid] = []
            per.setdefault(sid, []).append("\t".join((row.get(c) or "").replace("\t", " ").strip() for c in COLS))
            meta[sid] = (fname, m.group(2), inner, chainid)
    counts = {"files": len(per), "accepted": 0, "rejected": {}, "dropped_rows": dropped}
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


def merge(cache, work, day, store, log, issues):
    cache, rep = Path(cache), {"kaggle": {}, "relay": {}, "used": {}}
    table = json.loads((Path(work) / "carrefour_ids.json").read_text(encoding="utf-8")) if (Path(work) / "carrefour_ids.json").exists() else {}
    have = set()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            meta = kaggle_meta()
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(meta["lastUpdated"].replace("Z", "+00:00"))).total_seconds() / 3600
            rate, pairs, det = cross_check(cache, day, tmp)
            rep["kaggle"] = {"version": meta.get("currentVersionNumber"), "age_h": round(age, 1), "cross_check_rate": round(rate, 5),
                             "cross_check_pairs": pairs, "details": det}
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
                    fetch(path, Path(tmp) / "s.csv")
                    sid = ""
                    for row in csv.DictReader(open(Path(tmp) / "s.csv", encoding="utf-8", newline="")):
                        if (row.get("storeid") or "").strip():
                            sid = str(int(row["storeid"]))
                        names[sid] = row.get("storename") or names.get(sid, "")
                for chain, path in KAGGLE_CHAINS.items():
                    fetch(path, Path(tmp) / "k.csv")
                    c = import_chain(chain, Path(tmp) / "k.csv", cache, day, table, names if chain == "carrefour" else {})
                    rep["kaggle"][chain] = c
                    if c.get("new_mappings"):
                        (Path(work) / "carrefour_ids.json").write_text(json.dumps(table, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
                    log(f"kaggle {chain}: {c['files']} files, {c['accepted']} accepted, rejected: {c['rejected'] or 'none'}, dropped rows: {c['dropped_rows'] or 'none'}")
                    if c["accepted"]:
                        have.add(chain)
                        rep["used"][chain] = "kaggle"
                    (Path(tmp) / "k.csv").unlink()
            log(f"kaggle: gate {rep['kaggle']['gate']} (age {age:.1f} h, match {rate:.4%} on {pairs} pairs), used for {sorted(have)}")
        except Blocked as e:
            rep["kaggle"]["error"] = str(e)
            issues.set("Kaggle download blocked", True, f"{day}: {e}. Falling back to the PC relay / last good data.")
        except Exception as e:  # noqa: BLE001 - any Kaggle trouble: fall back, never fail the run
            rep["kaggle"]["error"] = f"{type(e).__name__}: {e}"[:300]
        # the PC relay for whatever Kaggle did not supply (newest relay release <= 7 days)
        need = [c for c in RELAY_CHAINS if c not in have]
        for back in range(0, 8):
            d = (datetime.strptime(day, "%Y%m%d") - timedelta(days=back)).strftime("%Y%m%d")
            tag = f"relay-{d[:4]}-{d[4:6]}-{d[6:]}"
            snap = Path(tmp) / f"relay-{d}.parquet"
            try:
                if store.get_asset(tag, snap.name, snap) and store.get_asset(tag, H.items_path(snap).name, H.items_path(snap)):
                    relay_dir = Path(tmp) / "relay"
                    H.to_cache(snap, relay_dir)
                    n = 0
                    for f in relay_dir.glob("*.tsv"):
                        chain = f.stem.split("-")[0]
                        if chain in need and not (cache / f.name).exists():
                            for ext in (".tsv", ".date", ".src"):
                                (cache / f.with_suffix(ext).name).write_bytes(f.with_suffix(ext).read_bytes())
                            n += 1
                            rep["used"].setdefault(chain, f"pc-relay {d}")
                    rep["relay"] = {"release": tag, "branches": n, "age_days": back}
                    break
            except Exception as e:  # noqa: BLE001
                rep["relay"] = {"error": f"{type(e).__name__}: {e}"[:200]}
                break
        else:
            rep["relay"] = {"release": None, "note": "no relay release in the last 7 days"}
    for c in RELAY_CHAINS:
        rep["used"].setdefault(c, "last good data (<= 7 days) or excluded")
    return rep
