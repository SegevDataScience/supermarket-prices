"""Price data for the family page's free search, for the areas in family/regions.json.

Writes site/data/:
  places.json        localities in the areas (closed list): [{n: name, c: code, la, lo}]
  streets/<code>.json  the locality's official street names (data.gov.il)
  stores.json        every branch in the areas: name, kind, coordinates, price date
  products.json      [[key, name, weighted]] - real barcodes are shared across chains
  refs.json          the app's reference products (same product as the app for known items)
  s/<i>.json         one branch's prices: [[product index, price], ...]
Run on the PC (all chains answer from Israel): python family/build_regions.py
"""
import json
import re
import random
import time
import shutil
import os
import subprocess
import sys
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("IL_SUPERMARKET_PLUGIN_DIR", str(ROOT / "vendor" / "il-supermarket-compare"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ["SUPERMARKET_OFFLINE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "family"))
import app  # noqa: E402
import integrity as I  # noqa: E402  family/integrity.py: the data-integrity controls

sys.path.insert(1, str(app.SCRIPTS_DIR))
import chains as V  # noqa: E402  vendor
import find_stores as FS  # noqa: E402  vendor (geocode cache, locate_store, is_supermarket)

LIVE = ROOT / "site" / "data"  # what the local app and the published page read
OUT = ROOT / "site" / "data.build"  # built here, then swapped in at once: never half-built data on view
WORK = app.WORK_DIR
DATAGOV = "https://data.gov.il/api/3/action/datastore_search"
STREETS_RES = "9ad3862c-8391-4b2f-84a4-2d4c68625f4b"
PLACES_RES = "5c78e9fa-c2e2-4771-93ff-7f400a12f7ba"
SLACK_KM = 3.0  # stores this far beyond an area still count (a street at the edge with a wider search)


def log(*a):
    print(*a, flush=True)


def datagov(resource):
    rows, offset = [], 0
    while True:
        r = requests.get(DATAGOV, params={"resource_id": resource, "limit": 32000, "offset": offset}, timeout=120).json()
        part = r["result"]["records"]
        rows += part
        offset += len(part)
        if not part or offset >= r["result"]["total"]:
            return rows


def cached(name, fn, days=30):
    path = WORK / f"regions-{name}.json"
    if path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < days * 86400:
        return json.loads(path.read_text(encoding="utf-8"))
    data = fn()
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def main():
    cfg = json.loads((ROOT / "family" / "regions.json").read_text(encoding="utf-8"))
    regions = cfg["regions"]
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "s").mkdir(exist_ok=True)
    (OUT / "streets").mkdir(exist_ok=True)

    # ---- area centres ----
    for rg in regions:
        rg["xy"] = app.settlement_centre(rg["center"])
        if not rg["xy"]:
            raise SystemExit(f"cannot locate area centre {rg['center']}")
    national = bool(cfg.get("national"))  # every locality and every branch in the country
    near = (lambda xy, extra=0.0: bool(xy)) if national else         (lambda xy, extra=0.0: xy and any(app._km(xy, rg["xy"]) <= rg["radius"] + extra for rg in regions))

    # ---- localities (closed list): those of the areas' sub-districts, located once, within an area ----
    places_all = cached("places", lambda: datagov(PLACES_RES), days=60)
    name_of = lambda p: p["שם_ישוב"].strip()
    centres = {name_of(p): p for p in places_all}
    nafot = {p["סמל_נפה"] for p in places_all} if national else         {centres[rg["center"]]["סמל_נפה"] for rg in regions if rg["center"] in centres}
    # OpenStreetMap refusing us = localities and branches silently missing: don't build on that
    if not app.geocode_service_ok():
        raise SystemExit("the map service (OpenStreetMap) refuses requests right now - keeping the current data")
    places = []
    cand = [p for p in places_all if p["סמל_נפה"] in nafot]
    log(f"localities to check: {len(cand)} (sub-districts {sorted(nafot)})")
    unplaced = []
    for p in cand:
        xy = place_centre(p)
        if not xy:
            unplaced.append(name_of(p))
        elif near(xy):
            places.append({"n": name_of(p), "c": int(p["סמל_ישוב"]), "la": round(xy[0], 5), "lo": round(xy[1], 5)})
    # areas (no streets): "הרי ירושלים (אזור)" etc. - searched from the area's centre
    for area in cfg.get("areas", []):
        xy = app.settlement_centre(area["center"])
        if xy:
            places.append({"n": area["name"], "c": 0, "la": round(xy[0], 5), "lo": round(xy[1], 5)})
    log(f"localities not placed reliably (not in the list until the next run): {len(unplaced)} {unplaced[:30]}")
    places.sort(key=lambda x: x["n"])
    log(f"localities in the areas: {len(places)}")

    # ---- streets of those localities ----
    streets = cached("streets", lambda: datagov(STREETS_RES), days=30)
    by_code = {}
    for s in streets:
        by_code.setdefault(int(s["סמל_ישוב"]), set()).add(str(s["שם_רחוב"]).strip())
    for pl in places:
        names = sorted(n for n in by_code.get(pl["c"], ()) if n and n != pl["n"])
        (OUT / "streets" / f'{pl["c"]}.json').write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
    (OUT / "places.json").write_text(json.dumps(places, ensure_ascii=False), encoding="utf-8")

    # ---- branches in the areas ----
    job = str(uuid.uuid4())
    app.JOBS[job] = {"id": job, "status": "running", "created_at": app.time.time(), "last_activity_at": app.time.time()}
    env = os.environ.copy()
    today = datetime.now().strftime("%Y%m%d")
    if SKIP:  # a runner abroad: don't even try the Israel-only portals (their last good data is used instead)
        subprocess.run([sys.executable, str(app.EXT_SCRIPT), "stores", "--chains",
                        ",".join(k for k in app.EXTRA_CHAIN_NAMES if k not in SKIP)],
                       cwd=str(WORK), env=env, capture_output=True, timeout=600, check=False)
    else:
        app.refresh_extra_store_lists(job, env)
    week_ago = (datetime.now() - timedelta(days=I.FALLBACK_DAYS)).strftime("%Y%m%d")
    codes = FS.city_names()
    rows = []
    for chain in V.all_chain_keys():
        try:
            if chain in SKIP:
                raise RuntimeError("not reachable from this runner")
            rows += V.cached_json(f"stores-{chain}", lambda c=chain: V.stores_for(c))
        except Exception as exc:  # noqa: BLE001 - the chain's store list failed today: its last list (<= 7 days) instead,
            old = sorted(app.CACHE_DIR.glob(f"stores-{chain}-*.json"))  # so its branches still count as expected
            old = [p for p in old if p.stem.rsplit("-", 1)[-1] >= (datetime.now() - timedelta(days=I.FALLBACK_DAYS)).strftime("%Y%m%d")]
            if old:
                rows += json.loads(old[-1].read_text(encoding="utf-8"))
                log(f"{chain}: store list failed today ({exc}) - using {old[-1].name}")
            else:
                log(f"skip {chain}: {exc} (no store list within {I.FALLBACK_DAYS} days)")
    for key in app.EXTRA_CHAIN_NAMES:  # today's list, else the newest one up to 7 days old (the branches stay expected)
        lists = [p for p in sorted(app.CACHE_DIR.glob(f"stores-{key}-*.json")) if p.stem.rsplit("-", 1)[-1] >= week_ago]
        if lists:
            rows += json.loads(lists[-1].read_text(encoding="utf-8"))
            if not lists[-1].stem.endswith(today):
                log(f"{key}: no store list today - using {lists[-1].name}")
    stores = []
    nulls_before = app.vendor_geo_nulls()
    for s in rows:
        c = str(s.get("city") or "").strip()
        s["city"] = codes.get(c.lstrip("0"), c) if c.isdigit() else c
        if not s["city"] or s["city"] == "0" or not FS.is_supermarket(s) \
                or app.NOT_SUPERMARKET_RE.search(f'{s.get("name", "")} {s.get("address", "")}'):
            continue
        town = app.settlement_centre(s["city"])
        if not near(town, SLACK_KM + 6):
            continue
        xy, approx = FS.locate_store(s), False
        if xy and town and app._km(xy, town) > app.MAX_FROM_TOWN_KM:
            xy = None  # a same-named street in another town
        if not xy:
            g, level = app.locate_store_better({**s, "chain_name": app.CHAIN_NAMES.get(s["chain"], s.get("chain_name"))})
            xy, approx = g, level == "city"
        if near(xy, SLACK_KM):
            stores.append({**s, "xy": xy, "approx": approx})
    log(f"branches in the areas: {len(stores)}")
    purged = app.forget_failed_vendor_lookups(nulls_before)
    if purged or app.GEO_STATE["failures"] > 20:
        # never fail the run because of the map service: new branches it could not place wait for the next run
        GEO_NOTE.append(f"the map service refused {app.GEO_STATE['failures']} lookups ({purged} branch lookups to retry next run)")
        log("warning: " + GEO_NOTE[-1])

    # ---- newest prices for all of them (fresh_prices.py, 40 per call) ----
    refs = [f'{s["chain"]}:{s["store_id"]}' for s in stores] + [f'{d["chain"]}:{d["store_id"]}' for d in app.DELIVERY_STORES]
    ok, failed = set(), {r: "not reachable from this runner (Israel-only portal)" for r in refs if r.split(":")[0] in SKIP}
    refs = [r for r in refs if r not in failed]
    for i in range(0, len(refs), 40):
        part = refs[i:i + 40]
        out = subprocess.run([sys.executable, "-B", str(app.FRESH_SCRIPT), *part], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=3600, env=env).stdout
        ok |= {f"{c}:{n}" for c, n in app.OK_LINE.findall(out)}
        failed.update({ref: why.strip() for ref, why in FAIL_LINE.findall(out)})
        log(f"prices {min(i + 40, len(refs))}/{len(refs)}: ok {len(ok)}")
    entries = [(store_meta(s), False) for s in stores] + [(store_meta({**d, "chain_name": app.CHAIN_NAMES.get(d["chain"])}, True), True)
                                                         for d in app.DELIVERY_STORES]
    finish(entries, ok, failed, today, len(places), network=True)


# IL_SKIP_CHAINS: chains this runner can't reach (the Actions fallback abroad); they keep their last good files
SKIP = {c for c in os.environ.get("IL_SKIP_CHAINS", "").split(",") if c}
GEO_NOTE = []  # map-service trouble: reported in health.json, never fatal
FAIL_LINE = re.compile(r"^FAIL\s+([A-Za-z_]+:\d+)\s+(.*)$", re.M)


def store_meta(s, delivery=False):
    label = app.tidy_store_name(f'{s.get("chain_name") or app.CHAIN_NAMES.get(s["chain"], s["chain"])} {s.get("name", "")}')
    return {"name": label, "ref": f'{s["chain"]}:{s["store_id"]}',
            "kind": "delivery" if delivery else ("convenience" if s["chain"] in app.CONVENIENCE_CHAINS else "store"),
            "addr": ", ".join(x for x in (s.get("address"), s.get("city")) if x),
            "la": round(s["xy"][0], 5) if not delivery else None, "lo": round(s["xy"][1], 5) if not delivery else None,
            "approx": bool(s.get("approx"))}


def short(why):
    """A failure reason, grouped: 'Rejected: only 3 of 500 rows ...' -> 'Rejected: only N of N rows ...'."""
    return re.sub(r"\d+", "N", why)[:90]


def finish(entries, fresh_ok, failed, today, n_places, network):
    """Products, per-branch price files, the integrity controls and health.json - then swap in, or stop and keep the
    current data when a fatal control fails. entries: [(store meta without date, is_delivery)]."""
    ctl, rnd = I.Controls(), random.Random()
    prev = app._read_json(LIVE / "health.json", {}) or {}
    for old in (OUT / "s").glob("*.json"):
        old.unlink()
    products, index, names, meta, price_rows = [], {}, [], [], []
    names_by_chain = defaultdict(dict)
    chain_rows = defaultdict(lambda: {"expected": 0, "priced": 0, "fallback": 0, "missing": Counter(), "rejected": 0,
                                      "reasons": Counter(), "raw": 0, "lines": 0, "published": 0, "drops": Counter(),
                                      "bad_check_digit": 0, "unit_inconsistent": 0, "dup_conflict": 0, "dates": []})
    funnel, processed, newest_listed, canary_pick, canary_seen = {}, {}, {}, {}, Counter()
    # Carrefour: one file per destination branch; files sharing an inner id compared by content (integrity.carrefour_*)
    car_check = I.carrefour_shared_inner(app.CACHE_DIR, today)
    car_table = app._read_json(Path(os.environ.get("IL_CARREFOUR_IDS") or WORK / "carrefour_ids.json"), {}) or {}
    car_new = {k: v for k, v in car_table.get("mappings", {}).items() if v.get("status") == "new"}
    car_mapped = sum(1 for p in app.CACHE_DIR.glob(f"carrefour-*-{today}.src") if "mapping" in p.read_text(encoding="utf-8"))
    carrefour_ids = {"mapped_today": car_mapped, "table_size": len(car_table.get("mappings", {})),
                     "new_to_review": car_new, "same_file": car_check["same_file"], "shared_inner_pairs": car_check["pairs"],
                     "rejected": car_check["rejected"],
                     "blocked": car_table.get("blocked", {})}
    log(f"carrefour: {car_mapped} files accepted by the branch-ID table, {len(car_new)} new mappings to review, "
        f"{len(car_check['pairs'])} shared inner ids compared, {len(car_check['rejected'])} files rejected as copies / same file")
    ctl.add("carrefour_ids", not car_new and not car_check["rejected"],
            {"new": len(car_new), "pairs": len(car_check["pairs"]), "rejected": car_check["rejected"]},
            "no new mapping, no copied file", False, "review new mappings in carrefour_ids.json (status new -> reviewed)")
    ctl.add("map_service", not GEO_NOTE, "; ".join(GEO_NOTE) or "ok", "no refused lookups", False,
            "never fatal: branches it could not place are added on a later run")
    if SKIP:
        ctl.add("runner_skipped_chains", False, sorted(SKIP), "none", False, "Actions fallback: last good data for these chains")
    keys = [b["ref"] for b, _ in entries]
    ctl.add("store_key_unique", len(keys) == len(set(keys)) and all(":" in k for k in keys), len(keys) - len(set(keys)), 0, True,
            "a branch is always chain:store_id")
    for base, delivery in entries:
        ref = base["ref"]
        chain, sid = ref.split(":")
        cr = chain_rows[chain]
        if not delivery:
            cr["expected"] += 1
        why = failed.get(ref, "")
        if why.startswith("Rejected"):
            cr["rejected"] += 1
        if why:
            cr["reasons"][short(why)] += 1
        found = I.find_tsv(app.CACHE_DIR, chain, sid, today)
        if not found:
            cr["missing"][short(why) if why else "no price file within 7 days"] += 1
            continue
        tsv, tday = found
        source = I.source_of(tsv.with_suffix(".src").read_text(encoding="utf-8") if tsv.with_suffix(".src").exists() else "")
        if source in I.sources_off():  # one switch removes a source's data (e.g. Kaggle if the project goes commercial)
            cr["missing"][f"source {source} switched off"] += 1
            continue
        fallback = tday != today
        rows, read_drops = I.read_tsv(tsv)
        data = []
        for r in rows:
            key = I.product_key(chain, r)
            if key not in index:
                index[key] = len(products)
                products.append([key, r[1].strip(), 1 if r[5] == "1" else 0])
                names.append([])
            pi = index[key]
            names[pi].append(r[1].strip())
            names_by_chain[pi].setdefault(chain, r[1].strip())
            data.append([pi, round(r[2], 2)])
        data, dup_drops, conflicts = I.dedupe(data)
        i = len(meta)
        (OUT / "s" / f"{i}.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        price_rows.append(data)
        day = I.file_day(tsv, tday)
        meta.append({**base, "date": f"{day[:4]}-{day[4:6]}-{day[6:8]}", "src": source, **({"fallback": True} if fallback else {})})
        audit = app._read_json(tsv.with_suffix(".audit"), {}) or {}
        src = tsv.with_suffix(".src")
        processed[i] = src.read_text(encoding="utf-8").split("\t")[0].strip() if src.exists() else ""
        newest_listed[i] = audit.get("newest_on_portal", processed[i])
        lines = len(rows) + sum(read_drops.values())
        funnel[i] = {"lines": lines, "drops": Counter(read_drops) + Counter(dup_drops), "audit": bool(audit)}
        cr["priced"] += 0 if delivery else 1
        cr["fallback"] += fallback
        cr["raw"] += audit.get("raw", lines)
        cr["lines"] += lines
        cr["drops"].update(audit.get("drops", {}))
        cr["bad_check_digit"] += audit.get("bad_check_digit", 0)
        cr["unit_inconsistent"] += audit.get("unit_inconsistent", 0)
        cr["dup_conflict"] += len(conflicts) + len(audit.get("dup_conflicts", []))
        cr["dates"].append(day)
        if not delivery and not fallback:  # reservoir sample: one branch per chain kept in memory for the canary
            canary_seen[chain] += 1
            if rnd.random() < 1 / canary_seen[chain]:
                canary_pick[chain] = (i, {r[0].strip(): (r[2], r[1]) for r in rows})
    for i, ns in enumerate(names):  # one display name: the first word most chains agree on
        heads = Counter(n.split()[0] for n in ns if n.split())
        if heads:
            top = heads.most_common(1)[0][0]
            products[i][1] = max((n for n in ns if n.split() and n.split()[0] == top), key=len)
    known = {}
    for k, v in app._read_json(WORK / "ref_products.json", {}).items():
        name = k.split("|")[0].strip()
        if isinstance(v, dict) and v.get("code") and name not in known:
            hit = index.get(v["code"], index.get(str(v["code"]) + "~u"))
            if hit is not None:
                known[name] = hit
    (OUT / "products.json").write_text(json.dumps(products, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (OUT / "refs.json").write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    (OUT / "stores.json").write_text(json.dumps({"date": f"{today[:4]}-{today[4:6]}-{today[6:8]}", "stores": meta},
                                                ensure_ascii=False), encoding="utf-8")
    n, ex, per_store = clean_price_files(OUT)
    log(f"dropped {n} impossible prices, e.g. {ex[:4]}")
    moved = fix_far_stores(OUT) if network else []
    log(f"moved to their own town: {len(moved)} {moved[:5]}")
    shared, total = annotate_products(OUT)
    log(f"products sold in 2+ chains: {shared} of {total}")

    # ---- outliers: chain medians > 3x apart and > 5 NIS apart -> flagged (the page shows "מחיר חריג") ----
    final_rows = [json.loads((OUT / "s" / f"{i}.json").read_text(encoding="utf-8")) for i in range(len(meta))]
    prods = json.loads((OUT / "products.json").read_text(encoding="utf-8"))
    flagged = I.outliers(prods, I.chain_medians(prods, meta, final_rows))
    for pi in flagged:
        prods[pi] = prods[pi][:5] + [1]
    (OUT / "products.json").write_text(json.dumps(prods, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    generic_split = sum(1 for p in prods if str(p[0]).endswith("~u"))
    mism_n, mism_gen, mism = I.name_mismatches(prods, names_by_chain)
    log(f"outliers flagged: {len(flagged)} · generic codes split by unit: {generic_split} · name mismatches: {mism_n} (generic produce codes: {mism_gen})")

    # ---- price-controlled products: the official maximum prices (fetched daily), mapped to barcodes ----
    import controlled as K
    cdoc, cproblem, cchanges = K.update(WORK / "controlled_prices.json")
    ctrl = {"source_problem": cproblem, "fetched_at": (cdoc or {}).get("fetched_at"), "stale_since": (cdoc or {}).get("stale_since")}
    if cdoc:
        cmap, cunmapped, ccounts = K.map_products(cdoc, prods)
        over_chain, over_ex = K.over_max(cmap, meta, final_rows)
        (OUT / "controlled.json").write_text(json.dumps(
            {str(pi): [m["max"], m["max_eilat"], 1 if m["qty"] == m["regulated_qty"] else 0] for pi, m in cmap.items()},
            separators=(",", ":")), encoding="utf-8")
        ctrl.update(products=len(cdoc["products"]), mapped_products=len({m["source"] for m in cmap.values()}),
                    mapped_barcodes=len(cmap), per_product=ccounts, unmapped=cunmapped, over_max_total=sum(over_chain.values()),
                    over_max_per_chain=over_chain, changes_today=cchanges,
                    over_max_examples=[{"store": e["store"], "product": prods[e["product"]][1], "price": e["price"], "max": e["max"]}
                                       for e in over_ex[:15]])
        log(f"controlled: {len(cdoc['products'])} products, {len(cmap)} barcodes mapped, {sum(over_chain.values())} prices above the maximum")
    ctl.add("controlled_source", cproblem is None, cproblem or "ok", "reachable, parsed, no 30% drop", False,
            f"last good list from {ctrl['fetched_at']}" if cproblem else "")

    # ---- the row funnel: every line of every file either published or dropped with a reason ----
    unexplained = 0
    for i, f in funnel.items():
        f["drops"].update(per_store.get(i, {}))
        published = len(final_rows[i])
        f["unexplained"] = f["lines"] - published - sum(f["drops"].values())
        unexplained += abs(f["unexplained"])
        chain_rows[meta[i]["ref"].split(":")[0]]["published"] += published
        chain_rows[meta[i]["ref"].split(":")[0]]["drops"].update(f["drops"])
    ctl.add("rows_unexplained", unexplained == 0, unexplained, 0, True, "file lines - published - dropped with a reason")
    older = [meta[i]["ref"] for i in funnel if not meta[i].get("fallback") and processed[i] and newest_listed[i] != processed[i]]
    ctl.add("portal_newest_file", not older, len(older), 0, True, "we processed an older file than the newest listed" if older else "")
    newest_all = max((max(cr["dates"]) for cr in chain_rows.values() if cr["dates"]), default=today)
    chains_out, stale = {}, []
    for c, cr in sorted(chain_rows.items()):
        cov = round(cr["priced"] / cr["expected"], 3) if cr["expected"] else None
        usual = ((prev.get("chains") or {}).get(c) or {}).get("coverage")
        newest = max(cr["dates"]) if cr["dates"] else None
        age = (datetime.strptime(newest_all, "%Y%m%d") - datetime.strptime(newest, "%Y%m%d")).days if newest else None
        if newest is None or age > I.STALE_DAYS:
            stale.append(c)
        if cov is not None and usual:
            ctl.add(f"coverage_{c}", cov >= 0.9 * usual, cov, round(0.9 * usual, 3), False, "below 90% of the usual coverage")
        if cr["expected"]:
            ctl.add(f"rejected_{c}", cr["rejected"] <= 0.2 * cr["expected"], cr["rejected"], int(0.2 * cr["expected"]), False,
                    "validation rejected over 20% of the chain's files")
        chains_out[c] = {"name": app.CHAIN_NAMES.get(c, c), "expected": cr["expected"], "stores": cr["priced"], "coverage": cov,
                         "usual_coverage": usual, "fallback": cr["fallback"], "missing": dict(cr["missing"]),
                         "avg_items": round(cr["published"] / max(1, len(cr["dates"]))),
                         "oldest": min(cr["dates"]) if cr["dates"] else None, "newest": newest, "stale": c in stale,
                         "rejected": cr["rejected"], "reasons": dict(cr["reasons"].most_common(5)),
                         "funnel": {"raw": cr["raw"], "lines": cr["lines"], "published": cr["published"], "drops": dict(cr["drops"])},
                         "bad_check_digit": cr["bad_check_digit"], "unit_inconsistent": cr["unit_inconsistent"], "dup_conflict": cr["dup_conflict"]}
    ctl.add("stale_chains", not stale, len(stale), 0, False, ", ".join(stale))

    # ---- the canary: an independent re-read of a sample of today's files ----
    canary_res = {"skipped": "offline rebuild (no download)"}
    if network:
        import canary
        published = {i: {str(prods[pi][0]).split("~")[0]: p for pi, p in final_rows[i]} for i, _ in canary_pick.values()}
        canary_res = canary.run(meta, published, {i: t for i, t in canary_pick.values()}, processed, log=log)
        ctl.add("canary_mismatches", canary_res["mismatch_count"] == 0, canary_res["mismatch_count"], 0, True,
                f'{canary_res["checked"]} prices re-read independently')

    health = {"generated": datetime.now().astimezone().isoformat(timespec="minutes"), "data_date": newest_all,  # with the UTC offset
              "mode": "network" if network else "offline rebuild from the cache",
              "branches": len(meta), "products": len(prods), "localities": n_places, "chains": chains_out,
              "outliers": {"flagged": len(flagged), "rule": f"chain medians > {I.OUTLIER_RATIO:g}x and > {I.OUTLIER_NIS:g} NIS apart",
                           "generic_split_by_unit": generic_split,
                           "examples": [{"code": str(prods[pi][0]), "name": prods[pi][1], "low": lo, "high": hi}
                                        for pi, (lo, hi) in list(flagged.items())[:15]]},
              "controlled_prices": ctrl,
              "carrefour_ids": carrefour_ids,
              # a chain with branches in its store list but no current prices (e.g. Mahsanei HaShuk when it stops
              # publishing): left out automatically, named on the page; back as soon as it publishes again
              "not_publishing": sorted(c for c, v in chains_out.items() if v["expected"] and not v["stores"]),
              "name_mismatches": {"count_all": mism_n, "generic_codes": mism_gen, "review": mism,
                                  "note": "packaged barcodes are unique - different wording is normal; generic produce codes are reused by chains"}, "canary": canary_res, "controls": ctl.items}
    health["notice"] = I.freshness_notice(health)  # the page shows these lines to every visitor (none when all is fresh)
    text = json.dumps(health, ensure_ascii=False, indent=1)
    (WORK / "health-last.json").write_text(text, encoding="utf-8")
    bad = ctl.failed()
    if bad:
        raise SystemExit("integrity controls failed - keeping the current data: " + "; ".join(f'{c["id"]}={c["value"]}' for c in bad))
    (OUT / "health.json").write_text(text, encoding="utf-8")
    keep = {d for cr in chain_rows.values() for d in cr["dates"]} | {today}
    I.tidy_cache(app.CACHE_DIR, keep, log=log)
    swap_in()
    log(f"done: {len(meta)} branches with prices, {len(prods)} products, {n_places} localities")


def rebuild_from_cache(day):
    """Rebuild products / price files / health from the cached files of `day` (no network, no geocoding): the
    branches and localities of the current site/data, prices from <chain>-<id>-<day>.tsv (or up to 7 days older)."""
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "s").mkdir(parents=True)
    shutil.copy2(LIVE / "places.json", OUT / "places.json")
    shutil.copytree(LIVE / "streets", OUT / "streets")
    cur = json.loads((LIVE / "stores.json").read_text(encoding="utf-8"))["stores"]
    entries = [({k: v for k, v in st.items() if k not in ("date", "fallback")}, st["kind"] == "delivery") for st in cur]
    finish(entries, set(), {}, day, len(json.loads((OUT / "places.json").read_text(encoding="utf-8"))), network=False)


def clean_price_files(folder):
    """The chains' own files have placeholder and typo prices (an orange at 0.01, a tomato at 10,000). Drop, with a
    reason: price_out_of_range (under 0.10 or 5,000 and up), price_5x_median (a barcode sold in 4+ branches, 5x away
    from its median). Duplicates in one branch: same price -> one (dup_same); different prices -> the product is left
    out of that branch (dup_conflict). Idempotent. Returns (rows dropped, examples, {branch index: {reason: n}})."""
    files = sorted((folder / "s").glob("*.json"), key=lambda f: int(f.stem))
    data = {f: json.loads(f.read_text(encoding="utf-8")) for f in files}
    by_code = {}
    for rows in data.values():
        for pi, price in rows:
            by_code.setdefault(pi, []).append(price)
    median = {pi: sorted(v)[len(v) // 2] for pi, v in by_code.items() if len(v) >= 4}
    dropped, examples, per_store = 0, [], {}
    for f, rows in data.items():
        reasons, keep = Counter(), []
        for pi, price in rows:
            m = median.get(pi)
            why = "price_out_of_range" if price < 0.10 or price >= 5000 else \
                  "price_5x_median" if (m and abs(price - m) > 3 and (price > 5 * m or price < m / 5)) else ""
            if why:
                reasons[why] += 1
                if len(examples) < 8:
                    examples.append((f.stem, pi, price, m))
            else:
                keep.append([pi, price])
        clean, dup, _ = I.dedupe(keep)
        reasons.update(dup)
        dropped += sum(reasons.values())
        if reasons:
            per_store[int(f.stem)] = dict(reasons)
        if len(clean) != len(rows):
            f.write_text(json.dumps(clean, separators=(",", ":")), encoding="utf-8")
    return dropped, examples, per_store


JS_NAFOT = range(71, 78)  # Judea and Samaria sub-districts


def west_of_green_line(lo, la=32.0):
    # no Judea-and-Samaria locality lies this far west (Alfei Menashe/Oranit ~34.98; in the south Hebron
    # hills the line bends west: סנסנה/אשכולות ~34.9)
    return lo < (34.85 if la < 31.55 else 34.93)


DISTRICTS = {1: "ירושלים", 2: "הצפון", 3: "חיפה", 4: "המרכז", 5: "תל אביב", 6: "הדרום"}  # first digit of סמל_נפה


def district_ok(display, nafa_code):
    """The map's answer names its district ("..., מחוז תל אביב, ישראל"); it must be the locality's official
    district (אפרת came back in מחוז תל אביב, אחווה of the south in Beit She'an). District, not sub-district:
    the sub-district names differ between data.gov and the map (עפולה / יזרעאל)."""
    named = [app._loose(n) for n in re.findall(r"מחוז ([^,]+)", display or "")]
    if nafa_code // 10 == 7:  # Judea and Samaria: no Israeli district in a right answer
        return not named
    want = DISTRICTS.get(nafa_code // 10)
    return not named or not want or any(app._loose(want) in n for n in named)


def place_centre(p):
    """A locality's centre from a settlement lookup that is checked against its official district; on a
    mismatch, once more by its English name; None when it can't be placed reliably."""
    name, nafa = " ".join(str(p["שם_ישוב"]).split()), str(p.get("שם_נפה") or "").strip()
    english = " ".join(str(p.get("שם_ישוב_לועזי") or "").split()).title()
    js = p["סמל_נפה"] in JS_NAFOT
    if "(שבט)" in name:
        return None  # a Bedouin tribe registration, not a place with shops
    plain = re.sub(r"\s*\(.*?\)", "", name).strip()  # "בן שמן (מושב)" -> "בן שמן"
    for q in dict.fromkeys([name] + ([english] if english else []) + ([plain] if plain != name else [])):
        if js:  # OpenStreetMap files Judea and Samaria under "ps": with "il" only, a same-named street in Israel comes back
            hit = app._nominatim(f"settlement-ilps:{q}", {"q": q, "featureType": "settlement", "countrycodes": "il,ps"}, with_name=True)
        else:
            hit = app._nominatim(f"settlement:{q}", {"q": q, "featureType": "settlement"}, with_name=True)
        if hit and district_ok(hit[2], p["סמל_נפה"]) and not (p["סמל_נפה"] in JS_NAFOT and west_of_green_line(hit[1], hit[0])):
            return hit[:2]
    return None


def misplaced_places(places, raw_by_code):
    """Certain errors only: a Judea-and-Samaria locality placed west of the Green Line."""
    return {pl["n"] for pl in places if pl.get("c") and pl["c"] in raw_by_code
            and raw_by_code[pl["c"]]["סמל_נפה"] in JS_NAFOT and west_of_green_line(pl["lo"], pl["la"])}


def hide_suspicious_places(folder):
    """No map service needed (--clean): hide misplaced localities and every branch placed through them
    (its town-centre position, or a street hit in the wrong town). The next full build looks them up again."""
    raw = {int(r["סמל_ישוב"]): r for r in json.loads((WORK / "regions-places.json").read_text(encoding="utf-8"))}
    places = json.loads((folder / "places.json").read_text(encoding="utf-8"))
    bad = misplaced_places(places, raw)
    if not bad:
        return []
    (folder / "places.json").write_text(json.dumps([pl for pl in places if pl["n"] not in bad], ensure_ascii=False), encoding="utf-8")
    doc = json.loads((folder / "stores.json").read_text(encoding="utf-8"))
    loose_bad = {app._loose(n) for n in bad}
    for st in doc["stores"]:
        town = st.get("addr", "").rsplit(",", 1)[-1].strip()
        if st.get("la") is not None and app._loose(town) in loose_bad and west_of_green_line(st["lo"], st["la"]):
            st["la"] = st["lo"] = None  # not shown in any radius (indices of data/s/<i>.json stay)
    (folder / "stores.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return sorted(bad)


def fix_far_stores(folder):
    """A branch must be in (or next to) its own town. A town lookup sometimes lands on a same-named street
    elsewhere ("מחסני השוק אפרת" showed up next to Dizengoff, Tel Aviv: there is an אפרת street). With the
    locality list (one settlement lookup per locality), a branch more than MAX_FROM_TOWN_KM from its town's
    centre is put at that centre and marked approximate. Idempotent. Returns the branches moved."""
    doc = json.loads((folder / "stores.json").read_text(encoding="utf-8"))
    places = json.loads((folder / "places.json").read_text(encoding="utf-8"))
    by_name = {}
    for p in places:
        if p.get("c"):
            by_name.setdefault(app._loose(p["n"]), p)
    def town_of(addr):
        t = app._loose(addr.rsplit(",", 1)[-1]) if addr else ""
        if not t:
            return None
        if t in by_name:
            return by_name[t]
        near = [p for n, p in by_name.items() if len(t) >= 4 and len(n) >= 4 and (n.startswith(t) or t.startswith(n))]
        return near[0] if len(near) == 1 else None  # "תל אביב" -> "תל אביב - יפו"; ambiguous: leave it
    moved = []
    for s in doc["stores"]:
        if s.get("la") is None:
            continue
        p = town_of(s.get("addr", ""))
        if p and app._km((s["la"], s["lo"]), (p["la"], p["lo"])) > app.MAX_FROM_TOWN_KM:
            moved.append(f'{s["name"]} ({s["addr"]})')
            s["la"], s["lo"], s["approx"] = p["la"], p["lo"], True
    if moved:
        (folder / "stores.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return moved


def annotate_products(folder):
    """products.json rows become [key, name, weighed, chains, brand]: in how many chains the product is sold (a product
    of one chain only - private label, internal code - is never the cross-chain reference: "חלבה" must not be
    Shufersal's own halva) and its manufacturer, from the price files. Idempotent."""
    products = json.loads((folder / "products.json").read_text(encoding="utf-8"))
    stores = json.loads((folder / "stores.json").read_text(encoding="utf-8"))["stores"]
    index = {row[0]: i for i, row in enumerate(products)}
    chains = [set() for _ in products]
    brand = [""] * len(products)
    for i, st in enumerate(stores):
        f = folder / "s" / f"{i}.json"
        if not f.exists():
            continue
        chain, sid = st["ref"].split(":", 1)
        for pi, _ in json.loads(f.read_text(encoding="utf-8")):
            chains[pi].add(chain)
        found = I.find_tsv(app.CACHE_DIR, chain, sid, st["date"].replace("-", ""))
        if found:
            for r in I.read_tsv(found[0])[0]:
                pi = index.get(I.product_key(chain, r))
                maker = r[7].strip() if len(r) > 7 else ""
                if pi is not None and maker and not brand[pi] and maker not in ("לא ידוע", "כללי", "0"):
                    brand[pi] = maker[:24]
    out = [[row[0], row[1], row[2], len(chains[i]), brand[i]] + row[5:6] for i, row in enumerate(products)]
    (folder / "products.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return sum(1 for c in chains if len(c) >= 2), len(out)


def swap_in():
    """Replace site/data with the finished build (retries: a file being served can block a rename briefly)."""
    old = LIVE.with_name("data.old")
    shutil.rmtree(old, ignore_errors=True)
    for attempt in range(30):
        try:
            if LIVE.exists():
                LIVE.rename(old)
            OUT.rename(LIVE)
            break
        except OSError:
            if old.exists() and not LIVE.exists():
                old.rename(LIVE)  # put the previous data back before retrying
            time.sleep(2)
    else:
        raise SystemExit("could not swap the new data in (site/data is in use)")
    shutil.rmtree(old, ignore_errors=True)


if __name__ == "__main__":
    if "--from-cache" in sys.argv:  # rebuild from the cached price files of a day: --from-cache 20261127
        rebuild_from_cache(sys.argv[sys.argv.index("--from-cache") + 1])
    elif "--clean" in sys.argv:  # only clean the current site/data
        print(clean_price_files(LIVE))
        print("hidden localities:", hide_suspicious_places(LIVE))
        print("moved branches:", fix_far_stores(LIVE))
        print("products in 2+ chains / all:", annotate_products(LIVE))
    else:
        main()
