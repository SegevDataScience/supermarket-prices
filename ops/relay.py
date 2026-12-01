"""PC relay for the chains GitHub Actions can't reach (Israel-only portals): download + validate, upload, forget.

    python ops/relay.py [--chains carrefour,victory,mahsaniashuk,hazihinam] [--store-dir DIR] [--keep]

Run daily by the Windows task "SupermarketRelay" (06:30 without waking the PC, and 30 min after logon to catch up -
a catch-up run waits until the PC is idle). Light by design (ops/light.py): a job object caps the whole run at 500 MB,
low priority, one branch at a time, leftover child processes killed on exit, skipped on battery below 30 %; the
heartbeat records the peak memory and run time. Everything happens in a temporary
folder that is deleted at the end; nothing stays on the PC. Uses the PC's existing GitHub login (Git Credential
Manager, in memory only). Uploads to the private data repo:
  release "relay-YYYY-MM-DD"   relay-YYYYMMDD.tar.gz: the validated per-branch files (.tsv/.date/.src/.audit) and the
                               chains' store lists - same validation as a direct download (fresh_prices.py: StoreId /
                               ChainId, the Carrefour branch-ID table, row funnel, duplicates, file-level checks)
  control/relay-heartbeat.json {at, ok, chains: {chain: {expected, ok, failed, newest}}}
Mahsanei HaShuk / Victory use laibcatalog.co.il's web API (their current source); a chain with no files today is
reported as such ("no files published"), and is included again automatically as soon as it publishes.
Portable: needs only Python + the repo + a GitHub login, so it can move to another always-on device.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ops"))
import history as H  # noqa: E402
import light as L  # noqa: E402
import pipeline as P  # noqa: E402

CHAINS = ["carrefour", "victory", "mahsaniashuk", "hazihinam"]
OK_LINE = re.compile(r"^ok\s+([A-Za-z_]+):(\d+)\s", re.M)
FAIL_LINE = re.compile(r"^FAIL\s+([A-Za-z_]+):(\d+)\s+(.*)$", re.M)


def gcm_token():
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", text=True,
                         capture_output=True, check=True).stdout
    tok = dict(line.split("=", 1) for line in out.splitlines() if "=" in line).get("password", "")
    if not tok:
        sys.exit("no GitHub credential from git")
    return tok


def store_ids(chain, cache, env, tries=3, wait=60):
    """Today's branch ids of a chain (its Stores file); an empty list is retried (a portal hiccup at 06:30 left
    Mahsanei HaShuk out of the 01.12.2026 relay, though it answered with 72 branches an hour later)."""
    for attempt in range(tries):
        ids = _store_ids(chain, cache, env)
        if ids or attempt == tries - 1:
            return ids
        time.sleep(wait)


STORE_ERRORS = {}  # chain -> the store-list command's last error line (into the heartbeat: a miss is never unexplained)


def _store_ids(chain, cache, env):
    if chain == "carrefour":
        code = ("import sys, json; sys.path.insert(0, r'%s'); import chains as V; "
                "print(json.dumps([s['store_id'] for s in V.cached_json('stores-carrefour', V.carrefour_stores)]))"
                % (ROOT / "vendor" / "il-supermarket-compare" / "skills" / "il-supermarket-compare" / "scripts"))
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=600)
        return json.loads(out.stdout.strip().splitlines()[-1]) if out.returncode == 0 and out.stdout.strip() else []
    try:
        out = subprocess.run([sys.executable, str(ROOT / "ext" / "extra_chains.py"), "stores", "--chains", chain], env=env,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        bad = [l for l in (out.stdout + out.stderr).splitlines() if l.startswith("FAIL") or "Error" in l]
        if bad:
            STORE_ERRORS[chain] = bad[-1][:200]
    except subprocess.TimeoutExpired:
        STORE_ERRORS[chain] = "stores command timed out (600 s)"
    lists = sorted(Path(cache).glob(f"stores-{chain}-*.json"))
    return [str(s["store_id"]) for s in json.loads(lists[-1].read_text(encoding="utf-8"))] if lists else []


def dispatch_pipeline(store, extra=None):
    """Start the daily pipeline now (workflow_dispatch, trigger=relay) - a second clock besides GitHub's cron, which
    did not fire for this repo on 01.12.2026. The pipeline skips itself if a scheduled run already succeeded today.
    The result goes into the relay heartbeat; a failure never fails the relay."""
    import urllib.request
    code = None
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/SegevDataScience/supermarket-prices/actions/workflows/pipeline.yml/dispatches",
            data=json.dumps({"ref": "main", "inputs": {"trigger": "relay"}}).encode(), method="POST",
            headers={"Authorization": "Bearer " + store.token, "Accept": "application/vnd.github+json",
                     "User-Agent": "supermarket-relay", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            code = r.status
    except Exception as e:  # noqa: BLE001
        code = f"{type(e).__name__}: {getattr(e, 'code', '')}"
    hb, sha = store.get_control("relay-heartbeat.json")
    store.put_control("relay-heartbeat.json", {**(hb or {}), **(extra or {}), "pipeline_dispatch": code}, sha)
    print("pipeline started:", code)


def pc_cutover(store, report, tmp):
    """After the automatic cutover (control/flags.json cutover=done), once: disable the old PC full-build task, and -
    pre-approved by the owner, only if the history backfill is confirmed in the private repo AND a restore test from
    it passes - delete the price/history data on this PC (the price cache + price data in the project folder; code,
    config, lists.json and history.json are kept). Logs every deleted path + size to control/cleanup-log.json."""
    flags, fsha = store.get_control("flags.json")
    if not flags or flags.get("cutover") != "done" or flags.get("pc_cleanup") == "done":
        return
    log = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}
    r = subprocess.run(["schtasks", "/change", "/tn", "SupermarketFamilyPage", "/disable"], capture_output=True, text=True)
    log["old_task_disabled"] = r.returncode == 0 or "cannot find" in (r.stderr or "").lower()
    import check_no_local_data as C
    log["before"] = [{"path": p, "bytes": b} for p, b in C.find()]
    # conditions: backfill confirmed (19.11 onwards) + a restore test from the private repo passes
    hist = store.list_assets("history-2026-11")
    backfill_ok = "full-20261119.parquet" in hist and "full-20261124.parquet" in hist and "delta-20261129.parquet" in hist
    restore_ok = False
    try:
        out = subprocess.run([sys.executable, "-I", str(ROOT / "ops" / "restore_history.py"), "--date", "20261129", "--out",
                              str(tmp / "restore-test")], capture_output=True, text=True, timeout=3600,
                             env={**os.environ, "DATA_TOKEN": store.token})
        restore_ok = out.returncode == 0 and re.search(r"restored 20261129: (\d+) branches, (\d+) rows", out.stdout) is not None             and int(re.search(r"(\d+) branches", out.stdout).group(1)) > 1000
        log["restore_test"] = out.stdout.strip().splitlines()[-1:] if out.stdout else out.stderr[-300:]
    except Exception as e:  # noqa: BLE001
        log["restore_test"] = f"failed: {e}"
    log.update(backfill_confirmed=backfill_ok, restore_passed=restore_ok)
    if backfill_ok and restore_ok:
        deleted = []
        for p, b in C.find():
            path = Path(p)
            if path.name in C.KEEP or str(path).startswith(str(tmp)):
                continue
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
            deleted.append({"path": p, "bytes": b})
        log["deleted"] = deleted
        log["after"] = [{"path": p, "bytes": b} for p, b in C.find() if not p.startswith(str(tmp))]
        flags["pc_cleanup"] = "done"
    else:
        log["deleted"] = []
        log["note"] = "conditions not met - nothing deleted; will retry on the next relay run"
    cur, sha = store.get_control("cleanup-log.json")
    store.put_control("cleanup-log.json", log, sha)
    flags["old_task_disabled"] = log["old_task_disabled"]
    store.put_control("flags.json", flags, fsha)
    report["_pc_cutover"] = {k: log[k] for k in ("old_task_disabled", "backfill_confirmed", "restore_passed")} | {"deleted": len(log["deleted"])}
    hb, hsha = store.get_control("relay-heartbeat.json")  # the result in the heartbeat ("Daily status" shows it)
    store.put_control("relay-heartbeat.json", {**(hb or {}), "pc_cutover": report["_pc_cutover"]}, hsha)


def note(store, **fields):
    """Merge fields into the heartbeat (a skip or an error - the day's results stay as they are)."""
    try:
        hb, sha = store.get_control("relay-heartbeat.json")
        store.put_control("relay-heartbeat.json", {**(hb or {}), **fields}, sha)
    except Exception as e:  # noqa: BLE001
        print("heartbeat note failed:", type(e).__name__)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chains", default=",".join(CHAINS))
    ap.add_argument("--store-dir", help="a local folder instead of the private repo (tests)")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder (debugging only)")
    ap.add_argument("--skip-if-done", action="store_true", help="exit if today's relay already succeeded (catch-up runs)")
    a = ap.parse_args()
    day = datetime.now().strftime("%Y%m%d")
    st = P.LocalStore(a.store_dir) if a.store_dir else P.GitHubStore(
        os.environ.get("DATA_REPO", "SegevDataScience/supermarket-prices-data"), gcm_token())
    if a.skip_if_done:
        hb, _ = st.get_control("relay-heartbeat.json")
        if hb and hb.get("day") == day and hb.get("complete") is True:  # an incomplete day is redone at the next logon
            print("today's relay already done")
            return
    mode, limits = ("06:30", None)
    if not a.store_dir:
        mode = "catch-up" if L.is_catch_up() else "06:30"
        if mode == "catch-up" and not L.wait_idle():
            print("the PC was not idle - skipped; the next logon catches up")
            return
        if L.on_low_battery():
            print("on battery below 30 % - skipped; the next logon catches up")
            note(st, last_skip={"at": datetime.now().astimezone().isoformat(timespec="seconds"), "reason": "battery"})
            return
        limits = L.limit()
    t0 = time.time()
    light = lambda: {"mode": mode, "limits": limits, "peak_mb": L.peak_mb(), "run_s": round(time.time() - t0)}  # noqa: E731
    tmp = Path(tempfile.mkdtemp(prefix="relay-"))
    cache, work = tmp / "cache", tmp / "work"
    cache.mkdir()
    work.mkdir()
    env = {**os.environ, "IL_SUPERMARKETS_CACHE": str(cache), "IL_SUPERMARKET_WORK_DIR": str(work),
           "PYTHONIOENCODING": "utf-8", "IL_SUPERMARKET_PLUGIN_DIR": str(ROOT / "vendor" / "il-supermarket-compare")}
    report = {}
    try:
        store = st
        car, _ = store.get_control("carrefour_ids.json")  # the reviewed Carrefour branch-ID table (control branch)
        if car:
            (work / "carrefour_ids.json").write_text(json.dumps(car, ensure_ascii=False), encoding="utf-8")
        for chain in a.chains.split(","):  # one chain, one branch at a time (fresh_prices.py runs a chain's branches in turn)
            ids = store_ids(chain, cache, env)
            ok, failed = set(), Counter()
            for i in range(0, len(ids), 40):
                out = subprocess.run([sys.executable, "-B", str(ROOT / "fresh_prices.py"), *[f"{chain}:{s}" for s in ids[i:i + 40]]],
                                     env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600).stdout
                ok |= {sid for _, sid in OK_LINE.findall(out)}
                failed.update(re.sub(r"\d+", "N", why)[:80] for _, _, why in FAIL_LINE.findall(out))
            dates = [p.read_text(encoding="utf-8").strip() for p in cache.glob(f"{chain}-*-{day}.date")]
            report[chain] = {"expected": len(ids), "ok": len(ok), "failed": dict(failed), "newest": max(dates, default=None),
                             "status": "ok" if ok else ("no files published" if ids else "no store list"),
                             **({"store_list_error": STORE_ERRORS[chain]} if not ids and chain in STORE_ERRORS else {})}
            print(chain, report[chain], flush=True)
        for f in cache.glob("*.src"):  # source tag, carried end to end (the build tags each branch with it)
            f.write_text(f.read_text(encoding="utf-8").rstrip() + " source=pc-relay", encoding="utf-8")
        # transport format = the history format: Parquet + zstd, integer agorot, descriptions once (+ store lists)
        refs = sorted({f"{m.group(1)}:{m.group(2)}" for f in os.listdir(cache)
                       if (m := re.match(r"([A-Za-z_]+)-(\d+)-\d{8}\.tsv$", f))})
        snap = tmp / f"relay-{day}.parquet"
        sn = H.snapshot(cache, refs, day, snap)
        lists = tmp / "lists"
        lists.mkdir()
        for f in cache.glob("stores-*.json"):
            shutil.copyfile(f, lists / f.name)
        P.tar_dir(lists, tmp / f"relay-{day}-stores.tar.gz")
        tag = f"relay-{day[:4]}-{day[4:6]}-{day[6:]}"
        size = 0
        for f in (snap, H.items_path(snap), tmp / f"relay-{day}-stores.tar.gz"):
            store.put_asset(tag, f.name, f)  # the privacy check runs inside put_asset
            size += f.stat().st_size
        cur, sha = store.get_control("relay-heartbeat.json")
        store.put_control("relay-heartbeat.json", {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                                   "ok": any(r["ok"] for r in report.values()), "day": day,
                                                   "complete": all(r["status"] != "no store list" for r in report.values()),
                                                   "chains": report, "release": tag, **light()}, sha)
        if not a.store_dir:
            pc_cutover(store, report, tmp)
            dispatch_pipeline(store, light())  # peak memory + run time of the whole run, uploads included
        print(f"relay done: {tag}, {sn['branches']} branches, {sn['rows']} rows, {size / 1e6:.2f} MB, peak {L.peak_mb()} MB")
    except BaseException as e:
        note(st, last_error={"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                             "error": f"{type(e).__name__}: " + re.sub(r"[A-Za-z]:[\\/]\S*", "<path>", str(e))[:160]}, **light())
        raise
    finally:
        if a.keep:
            print("kept", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
