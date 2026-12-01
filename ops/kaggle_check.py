"""Cross-check the Kaggle mirror (erlichsefi/israeli-supermarkets-2024) against our own direct downloads.

    python ops/kaggle_check.py --version 737 --day 20261129 [--chains stopmarket,keshet,yohananof] [--cache DIR]

For chains we download ourselves, Kaggle's parsed rows from the SAME source file (same file name) are compared with
our TSV for that branch: item code -> price in agorot. Prints JSON: pairs compared, matches, match rate, examples.
The mirror is untrusted input: CSV text only (never executed), read with the csv module, nothing kept afterwards.
Public download, no account (the file path must be URL-encoded).
"""
import argparse
import csv
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

DATASET = "erlichsefi/israeli-supermarkets-2024"
# Kaggle folder / file name -> our chain key
CHAINS = {"stopmarket": ("stopmarket/price_full_file_stop_market.csv", "Stop_Market"),
          "keshet": ("keshet/price_full_file_keshet.csv", "Keshet"),
          "yohananof": ("yohananof/price_full_file_yohananof.csv", "yohananof"),
          "osherad": ("osherad/price_full_file_osher_ad.csv", "osherad"),
          "tivtaam": ("tivtaam/price_full_file_tiv_taam.csv", "TivTaam"),
          "freshmarket": ("freshmarketandsuperdosh/price_full_file_fresh_market_and_super_dosh.csv", "freshmarket"),
          "doralon": ("doralon/price_full_file_dor_alon.csv", "doralon")}
csv.field_size_limit(10_000_000)


def agorot(s):
    s = (s or "").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None
    w, _, f = s.partition(".")
    return int(w) * 100 + int((f + "00")[:2])


def download(path, version, dest):
    url = (f"https://www.kaggle.com/api/v1/datasets/download/{DATASET}/{urllib.parse.quote(path, safe='')}"
           f"?datasetVersionNumber={version}")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "supermarket-prices-check"}), timeout=600) as r, \
            open(dest, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)


def ours(cache, chain, day):
    """{source file name: (store id, {item code: agorot})} for our TSVs of `day`."""
    out = {}
    for src in Path(cache).glob(f"{chain}-*-{day}.src"):  # day may be "*": any day in the cache (matched by file name)
        tsv = src.with_suffix(".tsv")
        if not tsv.exists():
            continue
        fname = src.read_text(encoding="utf-8").split("\t")[0].strip()
        prices = {}
        for line in tsv.read_text(encoding="utf-8").splitlines():
            p = line.rstrip("\r").split("\t")
            if len(p) > 2 and agorot(p[2]) is not None:
                prices.setdefault(p[0].strip(), agorot(p[2]))
        out[fname] = (src.stem.split("-")[1], prices, str(tsv))
    return out


def check(chain_key, version, day, cache, tmp):
    path, chain = CHAINS[chain_key]
    mine = ours(cache, chain, day)
    by_base = {re.sub(r"\.(gz|xml|zip)$", "", f, flags=re.I): v for f, v in mine.items()}
    dest = Path(tmp) / "k.csv"
    try:
        download(path, version, dest)
    except Exception as e:  # noqa: BLE001 - a missing file in that version: reported, not fatal
        return {"chain": chain, "day": day, "version": version, "error": str(e)[:200], "pairs": 0, "matches": 0}
    pairs = matches = 0
    bad, files_seen, sample = [], set(), []
    rnd = __import__("random").Random(day)
    with open(dest, encoding="utf-8", newline="") as fh:
        r = csv.DictReader(fh)
        fname = ""
        for row in r:
            # the file name / store id are given on the first row of each file only: carry them forward
            if (row.get("file_name") or "").strip():
                fname = re.sub(r"\.(gz|xml|zip)$", "", row["file_name"].strip(), flags=re.I)
            m = by_base.get(fname)
            if not m:
                continue
            files_seen.add(fname)
            sid, prices = m[0], m[1]
            code, kp = (row.get("itemcode") or "").strip(), agorot(row.get("itemprice"))
            if code in prices and kp is not None:
                pairs += 1
                if prices[code] == kp:
                    matches += 1
                # 5 random pairs (reservoir sample), with where each side was read from
                if len(sample) < 5 or rnd.random() < 5 / pairs:
                    rec = {"item": code, "store": sid, "kaggle_file": row.get("file_name") or fname, "kaggle_price": kp / 100,
                           "kaggle_read_from": f"Kaggle CSV {path} (dataset version {version})",
                           "our_file": fname, "our_price": prices[code] / 100, "our_read_from": m[2]}
                    if len(sample) < 5:
                        sample.append(rec)
                    else:
                        sample[rnd.randrange(5)] = rec
                elif len(bad) < 5:
                    bad.append({"store": sid, "item": code, "ours": prices[code] / 100, "kaggle": kp / 100})
    dest.unlink()
    return {"chain": chain, "day": day, "version": version, "same_files": len(files_seen), "our_files": len(mine),
            "pairs": pairs, "matches": matches, "rate": round(matches / pairs, 5) if pairs else None, "examples": bad,
            "sample": sample}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", type=int, required=True)
    ap.add_argument("--day", required=True)
    ap.add_argument("--chains", default="stopmarket,tivtaam,freshmarket")
    ap.add_argument("--cache", default=os.environ.get("IL_SUPERMARKETS_CACHE", str(Path.home() / ".cache" / "il-supermarkets")))
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        res = [check(c, a.version, a.day, a.cache, tmp) for c in a.chains.split(",")]
    pairs, matches = sum(r["pairs"] for r in res), sum(r["matches"] for r in res)
    print(json.dumps({"day": a.day, "version": a.version, "pairs": pairs, "matches": matches,
                      "rate": round(matches / pairs, 5) if pairs else None, "chains": res}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
