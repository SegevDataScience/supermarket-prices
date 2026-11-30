"""First upload to the private data repo, from the PC's price cache (run once, on the PC).

    python ops/backfill.py --git-credential [--store-dir DIR] [--site-bundle site.tar.gz] [--dry-run]

Uses the PC's existing GitHub login (Git Credential Manager), in memory only - never written or printed. Run once;
after it the PC never uploads again. Uploads:
  history-YYYY-MM releases   full-<first day>.parquet (+ .items) and delta-<day>.parquet (+ .items) for every day the
                             cache has price files, from 19.11 on; gaps (days with no files) are listed
  state release              snapshot(.items).parquet, registry.parquet, state.tar.gz (allow-listed state files),
                             and the site bundle if given (site.tar.gz, or another asset name for tests)
  control branch             carrefour_ids.json, heartbeat.json (no runner yet), lock.json (free), flags.json
                             ({"vm_enabled": false}: the watchdog does not run the fallback or the "VM down" alert yet)
Large files go to Release assets only - nothing big is committed.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "ops"), str(ROOT / "family")]
import history as H  # noqa: E402
import pipeline as P  # noqa: E402

CACHE = Path(os.environ.get("IL_SUPERMARKETS_CACHE", Path.home() / ".cache" / "il-supermarkets"))
WORK = ROOT / ".il-supermarket-work"
FIRST_DAY = "20261119"


def control(store):
    """The small files on the control branch (kept if already there; the lock is reset to free)."""
    for name, obj in (("carrefour_ids.json", json.loads((WORK / "carrefour_ids.json").read_text(encoding="utf-8"))),
                      ("flags.json", {"vm_enabled": False, "note": "set true after the VM's first successful run"}),
                      ("heartbeat.json", {"note": "no runner yet", "backfill": datetime.now().isoformat(timespec="seconds")}),
                      ("lock.json", {"holder": None})):
        cur, sha = store.get_control(name)
        if cur is None or name == "lock.json":
            store.put_control(name, obj, sha)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--git-credential", action="store_true", help="use the PC's Git Credential Manager login (in memory only)")
    ap.add_argument("--store-dir")
    ap.add_argument("--site-bundle")
    ap.add_argument("--site-asset", default="site.tar.gz")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--control-only", action="store_true", help="only the control branch files (a rerun)")
    a = ap.parse_args()
    if a.store_dir:
        store = P.LocalStore(a.store_dir)
    else:
        # the PC's existing GitHub login, asked from git's credential helper the way `git push` does: kept in memory only
        out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", text=True,
                             capture_output=True, check=True).stdout
        token = dict(line.split("=", 1) for line in out.splitlines() if "=" in line).get("password", "")
        if not token:
            sys.exit("no GitHub credential from git")
        store = P.GitHubStore(os.environ.get("DATA_REPO", "SegevDataScience/supermarket-prices-data"), token)
    names = os.listdir(CACHE)
    days = sorted({m.group(1) for n in names if (m := re.match(r"[A-Za-z_]+-\d+-(\d{8})\.tsv$", n)) and m.group(1) >= FIRST_DAY})
    refs = sorted({f"{m.group(1)}:{m.group(2)}" for n in names if (m := re.match(r"([A-Za-z_]+)-(\d+)-\d{8}\.tsv$", n))})
    d0, d1 = datetime.strptime(FIRST_DAY, "%Y%m%d"), datetime.strptime(days[-1], "%Y%m%d")
    every = [(d0 + timedelta(days=i)).strftime("%Y%m%d") for i in range((d1 - d0).days + 1)]
    print(f"days with price files: {days}")
    print(f"gaps (no price files on the PC that day): {[d for d in every if d not in days]}")
    tmp = Path(tempfile.mkdtemp(prefix="backfill-"))
    if a.control_only:
        days = []
    try:
        prev, reg, report = None, None, []
        for day in days:
            snap = tmp / f"snap-{day}.parquet"
            sn = H.snapshot(CACHE, refs, day, snap, registry=reg)
            H.save_registry(sn["registry"], tmp / "registry.parquet")
            reg = tmp / "registry.parquet"
            month = f"history-{day[:4]}-{day[4:6]}"
            # a new full: the month's first day, or when coverage more than doubles (19-23.11 are the local app's
            # searches, 24.11 the first nationwide build) - a restore uses the latest full on or before the day
            if prev is None or prev[1][:6] != day[:6] or sn["branches"] > 2 * prev[2]:
                name, path = f"full-{day}.parquet", snap
            else:
                path = tmp / f"delta-{day}.parquet"
                H.delta(prev[0], snap, path, sn["registry"].new)
                name = path.name
            size = (path.stat().st_size + H.items_path(path).stat().st_size) / 1e6
            report.append((day, name, sn["branches"], sn["rows"], round(size, 2)))
            print(f"{day}: {name} {sn['branches']} branches {sn['rows']} rows {size:.2f} MB")
            if not a.dry_run:
                store.put_asset(month, name, path)
                store.put_asset(month, name.replace(".parquet", ".items.parquet"), H.items_path(path))
            prev = (snap, day, sn["branches"])
        if a.dry_run:
            return
        if a.control_only:
            control(store)
            return
        # state
        store.put_asset(P.STATE_TAG, "snapshot.parquet", prev[0])
        store.put_asset(P.STATE_TAG, "snapshot.items.parquet", H.items_path(prev[0]))
        store.put_asset(P.STATE_TAG, "registry.parquet", reg)
        st = tmp / "state"
        (st / "work").mkdir(parents=True)
        (st / "cache").mkdir()
        for n in P.WORK_STATE:
            if (WORK / n).exists():
                shutil.copyfile(WORK / n, st / "work" / n)
        for g in P.CACHE_STATE_GLOBS:
            for f in CACHE.glob(g):
                if not f.name.startswith("stores-") or f.stem.rsplit("-", 1)[-1] >= days[-1][:6] + "01":
                    shutil.copyfile(f, st / "cache" / f.name)
        P.tar_dir(st, tmp / "state.tar.gz")
        store.put_asset(P.STATE_TAG, "state.tar.gz", tmp / "state.tar.gz")
        if a.site_bundle:
            store.put_asset(P.STATE_TAG, a.site_asset, a.site_bundle)
        control(store)
        json.dump(report, open(tmp / "report.json", "w"))
        print("backfill done")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
