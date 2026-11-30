"""Is any price / history data stored on this machine? (acceptance L1 / L2)

    python ops/check_no_local_data.py            -> lists what it finds (path, size); exit 1 if any
    python ops/check_no_local_data.py --json     -> the same as JSON

Looks in: the price cache (~/.cache/il-supermarkets or IL_SUPERMARKETS_CACHE), the project's work folder
(.il-supermarket-work: price files, audits, health, controlled prices, geocode caches) and the built site data
(site/data, site/d, site/data.build, site/data.old), plus the temp folder for leftover run folders. Never reports
code, config, or the owner's saved lists (lists.json) and searches (history.json) - those are kept on purpose.
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = {"lists.json", "history.json", "config.json", "regions.json", "config.example.json"}
WORK_DATA = (".tsv", ".tsv.gz", ".date", ".src", ".audit", ".parquet", ".xml", ".gz")


def size(p):
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def find():
    found = []
    cache = Path(os.environ.get("IL_SUPERMARKETS_CACHE", Path.home() / ".cache" / "il-supermarkets"))
    if cache.exists() and any(cache.iterdir()):
        found.append(cache)
    work = ROOT / ".il-supermarket-work"
    if work.exists():
        for f in work.iterdir():
            if f.is_file() and f.name not in KEEP and (f.name.endswith(WORK_DATA) or f.name in (
                    "health-last.json", "controlled_prices.json", "carrefour_ids.json", "geocode_ui.json",
                    "geocode_approx.json", "regions-places.json", "regions-streets.json", "osm_shops.json")):
                found.append(f)
    for d in ("data", "d", "data.build", "data.old", "d.build"):
        if (ROOT / "site" / d).exists():
            found.append(ROOT / "site" / d)
    for pat in ("supermarket-run.*", "relay-*", "backfill-*", "perf-*"):
        found += [p for p in Path(tempfile.gettempdir()).glob(pat) if p.is_dir()]
    return [(str(p), size(p)) for p in found]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    items = find()
    if a.json:
        print(json.dumps({"found": [{"path": p, "bytes": b} for p, b in items], "total_bytes": sum(b for _, b in items)}))
    else:
        for p, b in items:
            print(f"{b / 1e6:10.1f} MB  {p}")
        print(f"{'NO price data on this machine' if not items else f'{len(items)} locations, {sum(b for _, b in items) / 1e6:.1f} MB'}")
    return 1 if items else 0


if __name__ == "__main__":
    sys.exit(main())
