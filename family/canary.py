"""Daily canary: re-read a sample of today's price files with separate, minimal parsing code (shares NO parsing
functions with fresh_prices.py / extra_chains.py - only the portal listing and download) and compare every sampled
price with (1) what our parser wrote and (2) what the build published.

Sample: up to 10 branches from different chains (all portal types), 50 products each, always including generic-code
produce sold by weight and by-weight meat. A file renamed since the build processed it is skipped with the reason.
"""
import gzip
import io
import random
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
MEAT = re.compile(r"עוף|בקר|הודו|חזה|כרעיים|שניצל|טחון|אנטריקוט|צלי|כבש")


def _unpack(raw):
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            return z.read(z.infolist()[0])
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    return raw


def independent_prices(raw):
    """{barcode: price} - every element that has ItemCode and ItemPrice children (any case), read with iterparse."""
    out = {}
    for _, el in ET.iterparse(io.BytesIO(_unpack(raw)), events=("end",)):
        code = price = None
        for c in el:
            t = c.tag.rsplit("}", 1)[-1].lower()
            if t == "itemcode":
                code = (c.text or "").strip()
            elif t == "itemprice":
                price = (c.text or "").strip()
        if code and price:
            try:
                out.setdefault(code, float(price))
            except ValueError:
                pass
            el.clear()
    return out


def run(stores, published, tsv_prices, processed_names, n_stores=10, n_items=50, log=print):
    """stores: stores.json rows; published: {store index: {product key: price}}; tsv_prices: {store index:
    {code: price}} (our parser's output); processed_names: {store index: file name the build used}."""
    sys.path.insert(0, str(ROOT))
    import fresh_prices as F  # listing + download only

    rnd = random.Random()
    by_chain = {}
    for i, st in enumerate(stores):
        c = st["ref"].split(":")[0]
        if st.get("kind") != "delivery" and i in processed_names and i in tsv_prices:
            by_chain.setdefault(c, []).append(i)
    chains = list(by_chain)
    rnd.shuffle(chains)
    checked, mismatches, skipped, sampled = 0, [], [], []
    for c in chains[:n_stores]:
        i = rnd.choice(by_chain[c])
        chain, sid = stores[i]["ref"].split(":")
        try:
            fname, fetch = (F.ext_source if chain in F.X.CHAINS else F.plugin_source)(chain, sid)
            if fname != processed_names[i]:
                skipped.append({"store": stores[i]["ref"], "why": f"newer file since the build ({fname})"})
                continue
            live = independent_prices(fetch())
        except Exception as e:  # noqa: BLE001 - a portal hiccup is reported, not fatal for the canary itself
            skipped.append({"store": stores[i]["ref"], "why": f"{type(e).__name__}: {str(e)[:80]}"})
            continue
        ours = tsv_prices[i]
        codes = [k for k in ours if k in live]
        produce = [k for k in codes if k.startswith("7290000000")][:5]
        meat = [k for k in codes if MEAT.search(ours[k][1])][:5]
        rest = [k for k in codes if k not in produce and k not in meat]
        pick = produce + meat + rnd.sample(rest, min(len(rest), n_items - len(produce) - len(meat)))
        pub = published.get(i, {})
        for k in pick:
            checked += 1
            mine = ours[k][0]
            if abs(mine - live[k]) > 0.005:
                mismatches.append({"store": stores[i]["ref"], "code": k, "file": live[k], "parsed": mine})
            elif k in pub and abs(pub[k] - live[k]) > 0.005:
                mismatches.append({"store": stores[i]["ref"], "code": k, "file": live[k], "published": pub[k]})
        sampled.append({"store": stores[i]["ref"], "items": len(pick), "produce": len(produce), "meat": len(meat)})
    log(f"canary: {checked} prices in {len(sampled)} branches, {len(mismatches)} mismatches, {len(skipped)} skipped")
    return {"checked": checked, "branches": sampled, "mismatches": mismatches[:20], "mismatch_count": len(mismatches), "skipped": skipped}
