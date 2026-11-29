"""Geo-test: can each chain's price portal be used from this machine (e.g. a GitHub Actions runner outside Israel)?

For every chain/portal: list the files, download the latest Stores file (count the stores), download + parse one
PriceFull file (count the items). Also checks the other sources the pipeline needs (data.gov.il, Nominatim, the
OpenStreetMap tiles are only used by visitors' browsers). Prints a markdown table; writes geotest.json.
No price data is kept: the cache is a temporary folder that is deleted at the end.

usage: python ops/geotest.py [out.json]
"""
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="geotest-"))
os.environ["IL_SUPERMARKETS_CACHE"] = str(TMP)  # the plugin and ext write their cache here (deleted at the end)
sys.path[:0] = [str(ROOT)]
import fresh_prices as F  # noqa: E402  (listing + download through each portal's own code; our tag reader)

V, X = F.V, F.X
SAMPLE = {"shufersal": "756", "carrefour": "2", "RamiLevi": "2", "osherad": "3", "TivTaam": "2", "doralon": "501",
          "freshmarket": "2", "Stop_Market": "2", "yohananof": "1", "Keshet": "1", "victory": "1", "mahsaniashuk": "1",
          "hazihinam": "201", "superyuda": "201", "yellow": "100", "shukhair": "4", "kingstore": "1", "supersapir": "13",
          "zolvebegadol": "3"}
PORTAL = {"shufersal": "Shufersal", "carrefour": "Carrefour"}


def portal_of(chain):
    if chain in X.CHAINS:
        p = X.CHAINS[chain]["portal"]
        return {"pp": "publishedprices (password)", "laib": "laib", "bina": "bina", "hazi": "hazi"}[p]
    return PORTAL.get(chain, "publishedprices")


def short(e):
    return f"{type(e).__name__}: {str(e)[:110]}".replace("|", "/").replace("\n", " ")


def test_chain(chain):
    row = {"chain": chain, "portal": portal_of(chain), "list": False, "stores": None, "download": False, "items": None, "error": "", "seconds": 0}
    t0 = time.time()
    try:  # 1. the Stores file (listing + download + parse)
        if chain in X.CHAINS:
            list_files, download = X.portal(chain)
            names = list_files("stores", None)
            row["list"] = bool(names)
            stores = X.store_rows(X.parse_xml(download(X.latest(names, X.STORES_FILE))), chain)
        else:
            stores = V.stores_for(chain)
            row["list"] = True
        row["stores"] = len(stores)
    except Exception as e:  # noqa: BLE001
        row["error"] = "stores: " + short(e)
    try:  # 2. one PriceFull (listing + download + parse with our tag reader)
        sid = SAMPLE.get(chain) or (str(stores[0]["store_id"]) if row["stores"] else "1")
        fname, fetch = (F.ext_source if chain in X.CHAINS else F.plugin_source)(chain, sid)
        row["list"] = True
        root = X.parse_xml(fetch()) if chain in X.CHAINS else V.parse_xml(fetch())
        row["download"] = True
        row["items"] = len(F.read_items(root))
        row["file"] = fname
    except Exception as e:  # noqa: BLE001
        row["error"] = (row["error"] + " | " if row["error"] else "") + "pricefull: " + short(e)
    row["seconds"] = round(time.time() - t0, 1)
    return row


def test_other():
    import requests
    out = []
    checks = [("data.gov.il (localities, streets, controlled prices)",
               lambda: requests.get("https://data.gov.il/api/3/action/package_show", params={"id": "price_controlled_consumer_products"}, timeout=30).json()["success"]),
              ("Nominatim (geocoding new branches)",
               lambda: bool(requests.get("https://nominatim.openstreetmap.org/search", params={"q": "ירושלים", "format": "json", "limit": 1},
                                         headers={"User-Agent": "il-supermarket-compare-geotest/1.0"}, timeout=30).json())),
              ("GitHub API", lambda: requests.get("https://api.github.com/zen", timeout=30).ok)]
    for name, fn in checks:
        try:
            out.append({"source": name, "ok": bool(fn()), "error": ""})
        except Exception as e:  # noqa: BLE001
            out.append({"source": name, "ok": False, "error": short(e)})
    return out


def main():
    rows = []
    for chain in V.all_chain_keys() + list(X.CHAINS):
        if chain in ("SalachD", "politzer"):
            continue  # not used by the site (no branches in the data)
        try:
            rows.append(test_chain(chain))
        except Exception:  # noqa: BLE001
            rows.append({"chain": chain, "portal": portal_of(chain), "list": False, "download": False, "error": traceback.format_exc()[-200:]})
        print(rows[-1], flush=True)
    other = test_other()
    where = os.environ.get("RUNNER_NAME") and f"GitHub Actions ({os.environ.get('RUNNER_OS')}, {os.environ.get('RUNNER_ARCH')})" or "local"
    try:
        import requests
        ip = requests.get("https://ipinfo.io/json", timeout=20).json()
        where += f" · {ip.get('country')} {ip.get('region', '')} · {ip.get('org', '')}"
    except Exception:  # noqa: BLE001
        pass
    lines = [f"## Geo-test from {where} ({time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())})", "",
             "| chain | portal | list OK | download OK | stores | items parsed | error |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['chain']} | {r['portal']} | {'✅' if r.get('list') else '❌'} | {'✅' if r.get('download') else '❌'} | "
                     f"{r.get('stores') if r.get('stores') is not None else '-'} | {r.get('items') if r.get('items') is not None else '-'} | {r.get('error', '')[:160]} |")
    lines += ["", "| other source | OK | error |", "|---|---|---|"] + [f"| {o['source']} | {'✅' if o['ok'] else '❌'} | {o['error']} |" for o in other]
    ok = sum(1 for r in rows if r.get("download"))
    lines += ["", f"**{ok} of {len(rows)} chains: PriceFull downloaded and parsed.**"]
    text = "\n".join(lines)
    print(text)
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("geotest.json")
    out.write_text(json.dumps({"where": where, "rows": rows, "other": other, "markdown": text}, ensure_ascii=False, indent=1), encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)  # no price data stays behind
