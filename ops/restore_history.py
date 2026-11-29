"""Restore the prices of any past day from the private data repo alone (the DR drill uses this).

    DATA_TOKEN=... python ops/restore_history.py --date 20261127 --out restored/            (from GitHub)
    python ops/restore_history.py --date 20261127 --out restored/ --store-dir local-store/  (a local copy)
    add --compare-cache DIR to check the result against the per-branch TSV files of that day in DIR (the drill)

Needs nothing but the private repo: the release "history-YYYY-MM" holds full-<day>.parquet (the first run of the
month) and delta-<day>.parquet (every later day), each with its .items.parquet (the product descriptions).
Restoring day D = that month's full + its deltas up to D, in order.
Output: <out>/snapshot-D.parquet and the per-branch TSV files (<chain>-<store>-<file day>.tsv/.date/.src).
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import history as H  # noqa: E402
from pipeline import GitHubStore, LocalStore  # noqa: E402


def plan(assets_by_month, day):
    """-> (month tag, full asset, [delta assets]) to rebuild `day`, or raise if the history has no such day."""
    month = f"history-{day[:4]}-{day[4:6]}"
    names = assets_by_month(month)
    fulls = sorted(n for n in names if n.startswith("full-") and ".items." not in n and n[5:13] <= day)
    if not fulls:
        raise SystemExit(f"no history for {day}: {month} has {names or 'nothing'}")
    full = fulls[-1]
    deltas = sorted(n for n in names if n.startswith("delta-") and ".items." not in n and full[5:13] < n[6:14] <= day)
    return month, full, deltas


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="YYYYMMDD")
    ap.add_argument("--out", required=True)
    ap.add_argument("--store-dir")
    ap.add_argument("--compare-cache")
    a = ap.parse_args(argv)
    t0 = time.time()
    store = LocalStore(a.store_dir) if a.store_dir else GitHubStore(
        os.environ.get("DATA_REPO", "SegevDataScience/supermarket-prices-data"), os.environ["DATA_TOKEN"])
    out = Path(a.out)
    (out / "assets").mkdir(parents=True, exist_ok=True)
    month, full, deltas = plan(store.list_assets, a.date)
    for n in [full, *deltas]:
        for name in (n, n.replace(".parquet", ".items.parquet")):  # each file and its items (dimension) file
            if not store.get_asset(month, name, out / "assets" / name):
                raise SystemExit(f"missing asset {month}/{name}")
    print(f"{month}: {full} + {len(deltas)} deltas ({', '.join(deltas) or 'none'})")
    snap = out / f"snapshot-{a.date}.parquet"
    nb, nr = H.apply(out / "assets" / full, [out / "assets" / n for n in deltas], snap)
    H.to_cache(snap, out)
    print(f"restored {a.date}: {nb} branches, {nr} rows in {time.time() - t0:.0f} s -> {out}")
    if a.compare_cache:
        ref = out / f"reference-{a.date}.parquet"
        H.snapshot(a.compare_cache, list(H.rows_of(snap)), a.date, ref)
        same = H.rows_of(ref) == H.rows_of(snap)
        print(f"compare with {a.compare_cache}: {'MATCH' if same else 'DIFFERENT'}")
        return 0 if same else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
