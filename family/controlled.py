"""Price-controlled products (מחירי מוצרי צריכה בפיקוח): fetch the official maximum prices, keep a versioned list with a
change log, map them to barcodes in our catalogue, and find store prices above the (proportional) maximum.

Source: data.gov.il dataset "price_controlled_consumer_products" (Ministry of Economy; the same list as the gov.il page
https://www.gov.il/he/departments/dynamiccollectors/food-price-control-search, which blocks automated access). Its
records: product, update date, consumer price incl. VAT, price without VAT, Eilat price - with the full price history.

Prices always come from the source; nothing here invents or estimates a maximum price. The dataset has no package
size, so REGULATED holds the regulated quantity of each controlled product (a regulatory definition that changes only
with a new price-control order) and how to recognise it in the chains' product names. A controlled product the source
lists that REGULATED doesn't know is reported as unmapped in health.json - never guessed. Products whose regulated
weight isn't certain (bread, challah, butter) are deliberately unmapped.

"Similar product" rule (gov.il): eggs, white cheese, hard cheeses, drinking milk (carton and bag), eshel, gil, sour and
sweet cream - a package of 50% or more of the regulated quantity has a proportional maximum price.
"""
import json
import re
from datetime import datetime
from pathlib import Path

import requests

DATASET = "price_controlled_consumer_products"
API = "https://data.gov.il/api/3/action/"
SOURCE_PAGE = "https://www.gov.il/he/departments/dynamiccollectors/food-price-control-search"
MAX_DROP = 0.30  # fewer products than the last good list by more than this: the source changed - keep the last good

# regulated quantity (g / ml / eggs), the source name, how the chains name it (all of `need`, none of `avoid`), fat %
_MILK_AVOID = r"מועשר|ללא לקטוז|אורגני|ESL|גולשה|שוקו|בננה|תות|קפה|סויה|שקדים|שיבולת|עיזים|כבשים|רזה|0%|דל לקטוז|בקבוק|מפוסטר בטמפ|יוטבתה|יטבתה|נמסיס|עמיד"
REGULATED = [
    {"source": "חלב טרי בקרטון 3% שומן (רגיל)", "qty": 1000, "unit": "ml", "need": [r"^חלב"], "pct": 3, "pack": r"קרטון", "avoid": _MILK_AVOID + r"|שקית"},
    {"source": "חלב טרי בקרטון 1% שומן (רגיל)", "qty": 1000, "unit": "ml", "need": [r"^חלב"], "pct": 1, "pack": r"קרטון", "avoid": _MILK_AVOID + r"|שקית"},
    {"source": "חלב טרי בשקית 3% שומן (רגיל)", "qty": 1000, "unit": "ml", "need": [r"^חלב"], "pct": 3, "pack": r"שקית", "avoid": _MILK_AVOID + r"|קרטון"},
    {"source": "חלב טרי בשקית 1% שומן (רגיל)", "qty": 1000, "unit": "ml", "need": [r"^חלב"], "pct": 1, "pack": r"שקית", "avoid": _MILK_AVOID + r"|קרטון"},
    {"source": "ביצי מאכל - גודל גדול (L)", "qty": 12, "unit": "eggs", "need": [r"^(\d+\s*)?ביצ"], "size": r"(?<![A-Z])L(?![A-Z])|לארג|גדול", "avoid": r"XL|ענק|M(?![A-Z])|מדיום|אורגני|חופש|אומגה|שוקולד|הפתעה|קינדר|קוויל|שליו|מבושל|יפני|פלוס"},
    {"source": "ביצי מאכל - גודל מדיום (M)", "qty": 12, "unit": "eggs", "need": [r"^(\d+\s*)?ביצ"], "size": r"(?<![A-Z])M(?![A-Z])|מדיום|בינוני", "avoid": r"XL|ענק|(?<![A-Z])L(?![A-Z])|לארג|אורגני|חופש|אומגה|שוקולד|הפתעה|קינדר|קוויל|שליו|מבושל|פלוס"},
    {"source": "ביצי מאכל- גודל ענק (XL)", "qty": 12, "unit": "eggs", "need": [r"^(\d+\s*)?ביצ"], "size": r"XL|ענק", "avoid": r"אורגני|חופש|אומגה|שוקולד|הפתעה|קינדר|קוויל|שליו|מבושל|פלוס"},
    {"source": "גבינה לבנה 5%", "qty": 250, "unit": "g", "need": [r"^גבינה (רכה )?לבנה"], "pct": 5, "avoid": r"עיזים|כבשים|ללא לקטוז|פרו|חלבון|זיתים|שום|שמיר|עשבי|בטעם|אורגני|קלה|מועשר"},
    {"source": "גבינה חצי קשה גלבוע 22% שומן", "qty": 1000, "unit": "g", "need": [r"^(גבינת |גבינה צהובה |גבינה )?גלבוע"], "pct": 22, "by_weight": True, "avoid": r"עיזים|מעושנת|פרוס דק|מגורד|פתיתי"},
    {"source": "גבינה חצי קשה עמק (רגילה) 28% שומן", "qty": 1000, "unit": "g", "need": [r"^(גבינת |גבינה צהובה |גבינה )?עמק"], "pct": 28, "by_weight": True, "avoid": r"פתיתי|מגורד|עיזים|מעושנת|לייט|קלה|ללא לקטוז|פיקנטי|עם|זיתים|9%|15%|16%|17%|18%"},
    {"source": "אשל 4.5% שומן", "qty": 200, "unit": "ml", "need": [r"^אשל"], "avoid": r"בטעם|פרי|תות|וניל|0%|1%|3%"},
    {"source": "גיל 3% שומן", "qty": 200, "unit": "ml", "need": [r"^גיל(?![א-ת])"], "avoid": r"לארא|בטעם|פרי|תות|וניל|0%|1%|4\.5"},
    {"source": "שמנת חמוצה 15% שומן רגילה", "qty": 200, "unit": "ml", "need": [r"^שמנת חמוצה"], "pct": 15, "avoid": r"PRESIDENT|PRESIDE|פרזידנט|מועשר|לייט|קלה|9%|27%|בטעם|שום|עשבי|בצל"},
    {"source": "שמנת מתוקה 38% שומן", "qty": 250, "unit": "ml", "need": [r"^שמנת (מתוקה|להקצפה)"], "pct": 38, "avoid": r"נטול לקטוז|צמחית|לבישול|32%|10%|15%|לייט|ללא לקטוז|קוקוס"},
    {"source": "מלח מטבח רגיל, מלח מטבח מעולה", "qty": 1000, "unit": "g", "need": [r"^מלח (שולחן|מטבח|הארץ|עדין|דק)"], "proportional": False, "avoid": r"עדין|צנצנת|גס|ים|הימלאיה|ורוד|יוד|לימון|שום|תבלין|מעושן|דל נתרן|אטלנטי|מעודן|בלוק|ליקוק|בטעם"},
    {"source": "מלח שולחן מעולה ומלח שולחן מעולה גס", "qty": 1000, "unit": "g", "need": [r"מלח"], "proportional": False, "unmapped_reason": "same names as the kitchen salt above - can't be told apart by name"},
    {"source": "לחם אחיד (כהה)", "unmapped_reason": "the regulated weight is not in the dataset"},
    {"source": "לחם אחיד (כהה) פרוס וארוז", "unmapped_reason": "the regulated weight is not in the dataset"},
    {"source": "לחם לבן", "unmapped_reason": "the regulated weight is not in the dataset"},
    {"source": "לחם לבן פרוס וארוז", "unmapped_reason": "the regulated weight is not in the dataset"},
    {"source": "חלה או מאפה שמרים", "unmapped_reason": "the regulated weight is not in the dataset"},
    {"source": "חמאה רגילה", "unmapped_reason": "the regulated weight is not in the dataset"},
]
PROPORTIONAL_MIN = 0.5  # a package of at least 50% of the regulated quantity gets a proportional maximum


class SourceProblem(RuntimeError):
    pass


def norm(s):
    return re.sub(r"\s+", " ", str(s or "").replace("׳", "'").replace("״", '"')).strip()


def parse(records):
    """Source records -> {product: current entry} (the newest update date per product) and the full history."""
    need = {"product", "update date", "consumers price includes VAT"}
    if not records:
        raise SourceProblem("no records")
    missing = need - set(records[0])
    if missing:
        raise SourceProblem(f"fields missing: {sorted(missing)}")
    current, history = {}, []
    for r in records:
        name = norm(r.get("product"))
        try:
            when = datetime.strptime(str(r["update date"]).strip(), "%d/%m/%Y").date().isoformat()
            price = float(r["consumers price includes VAT"])
        except (TypeError, ValueError):
            continue
        eilat = r.get("consumer price in Eilat")
        entry = {"product": name, "date": when, "max_price": price,
                 "max_price_eilat": float(eilat) if eilat not in (None, "") else None,
                 "retailer_price_no_vat": r.get("retailer pricre without VAT")}
        history.append(entry)
        if name not in current or when > current[name]["date"]:
            current[name] = entry
    if not current:
        raise SourceProblem("no product had a valid date and price")
    return current, history


def fetch(session=None):
    """All records of the dataset's datastore resource (paged)."""
    s = session or requests
    pkg = s.get(API + "package_show", params={"id": DATASET}, timeout=60).json()["result"]
    res = next(r for r in pkg["resources"] if r.get("datastore_active"))
    records, offset = [], 0
    while True:
        part = s.get(API + "datastore_search", params={"resource_id": res["id"], "limit": 1000, "offset": offset}, timeout=60).json()["result"]
        records += part["records"]
        offset += len(part["records"])
        if not part["records"] or offset >= part["total"]:
            break
    return records, f"https://data.gov.il/dataset/{DATASET}", pkg.get("metadata_modified")


def update(store_path, fetcher=fetch, now=None):
    """Fetch, check, and merge into the versioned list at store_path. On any source problem: keep the last good list
    (marked with its date) and return the problem. Returns (doc, problem or None, [changes])."""
    now = now or datetime.now()
    old = json.loads(store_path.read_text(encoding="utf-8")) if store_path.exists() else None
    try:
        records, url, modified = fetcher()
        current, history = parse(records)
        if old and len(current) < (1 - MAX_DROP) * len(old["products"]):
            raise SourceProblem(f"{len(current)} products, the last good list had {len(old['products'])}")
    except Exception as e:  # noqa: BLE001 - unreachable / blocked / changed: the last good list stays
        if old:
            old["stale_since"] = old.get("stale_since") or now.isoformat(timespec="minutes")
        return old, f"{type(e).__name__}: {str(e)[:160]}", []
    changes = list((old or {}).get("changes", []))
    new_changes = []
    if old:
        prev = {p["product"]: p for p in old["products"]}
        for name, e in current.items():
            p = prev.get(name)
            if p and abs(p["max_price"] - e["max_price"]) > 0.001:
                new_changes.append({"product": name, "old": p["max_price"], "new": e["max_price"], "date": e["date"], "seen": now.date().isoformat()})
            elif not p:
                new_changes.append({"product": name, "old": None, "new": e["max_price"], "date": e["date"], "seen": now.date().isoformat()})
    reg = {r["source"]: r for r in REGULATED}
    doc = {"fetched_at": now.isoformat(timespec="minutes"), "source_url": url, "source_page": SOURCE_PAGE,
           "source_modified": modified, "stale_since": None, "changes": changes + new_changes,
           "products": [{**e, "regulated_qty": reg.get(n, {}).get("qty"), "unit": reg.get(n, {}).get("unit"),
                         "ministry": "משרד החקלאות" if re.search(r"חלב|גבינ|אשל|גיל|שמנת|חמאה|ביצ", n) else "משרד הכלכלה",
                         "category": "חלב ומוצריו" if re.search(r"חלב|גבינ|אשל|גיל|שמנת|חמאה", n) else "ביצים" if "ביצ" in n
                         else "לחם" if re.search(r"לחם|חלה", n) else "מלח" if "מלח" in n else "אחר"}
                        for n, e in sorted(current.items())],
           "history_records": len(history)}
    tmp = store_path.with_name(store_path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(store_path)
    return doc, None, new_changes


def _amount(name):
    """(quantity, kind) from a product name: grams / ml (kg and litres x1000), or eggs."""
    n = norm(name)
    pack = re.search(r"(\d+)\s*[*xX×]\s*(\d+(?:\.\d+)?)\s*(ק\"?ג|קג|גרם|גר|ג'|ג(?![א-ת])|ליטר|מ\"?ל|מל(?![א-ת]))", n)
    if pack:  # "2*850 גרם": a multipack
        v, u = int(pack.group(1)) * float(pack.group(2)), pack.group(3)
        return (v * 1000 if re.match(r"ק|ליטר", u) else v), "w"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ק\"?ג|קג|קילו|גרם|גר|ג'|ג(?![א-ת])|ליטר|ל'|ל(?![א-ת])|מ\"?ל|מל(?![א-ת]))", n)
    if m:
        v, u = float(m.group(1)), m.group(2)
        return (v * 1000 if re.match(r"ק|ליטר|ל'|ל$", u) else v), "w"
    return None, None


def _eggs(name):
    m = re.search(r"(?<![\d.])(6|10|12|18|20|24|30)(?![\d.])", norm(name))
    return int(m.group(1)) if m else None


def map_products(doc, products):
    """{product index: {"source", "max", "max_eilat", "qty", "regulated_qty"}} for catalogue products that are a
    controlled product (or a proportional "similar product"); plus the unmapped controlled products with the reason."""
    by_src = {p["product"]: p for p in doc["products"]}
    rules = {r["source"]: r for r in REGULATED}
    mapping, unmapped, counts = {}, [], {}
    for src, cur in by_src.items():
        r = rules.get(src)
        if not r:
            unmapped.append({"product": src, "reason": "new controlled product - no regulated quantity known yet"}); continue
        if r.get("unmapped_reason"):
            unmapped.append({"product": src, "reason": r["unmapped_reason"]}); continue
        n = 0
        for pi, row in enumerate(products):
            name = norm(row[1])
            if row[2] == 1 and not r.get("by_weight"):
                continue  # sold by weight: only the hard cheeses are controlled per kg
            if not all(re.search(x, name) for x in r["need"]) or re.search(r["avoid"], name):
                continue
            if r.get("pct") is not None and not re.search(rf"(?<![\d.]){re.escape(str(r['pct']))}(?:\.0)?\s*%", name):
                continue
            if r.get("pack") and not re.search(r["pack"], name):
                continue
            if r.get("size") and not re.search(r["size"], name):
                continue
            if r["unit"] == "eggs":
                q = _eggs(name)
            elif row[2] == 1:
                q = r["qty"]  # by weight: the price is per kg
            else:
                q, _ = _amount(name)
            if not q:
                continue
            ratio = q / r["qty"]
            if ratio < PROPORTIONAL_MIN - 1e-9 or (r.get("proportional") is False and abs(ratio - 1) > 1e-9):
                continue  # under 50% of the regulated quantity: not controlled
            mapping[pi] = {"source": src, "max": round(cur["max_price"] * ratio, 2),
                           "max_eilat": round(cur["max_price_eilat"] * ratio, 2) if cur.get("max_price_eilat") else None,
                           "qty": q, "regulated_qty": r["qty"], "date": cur["date"]}
            n += 1
        counts[src] = n
        if not n:
            unmapped.append({"product": src, "reason": "no product in the catalogue matched the name / size"})
    return mapping, unmapped, counts


def tolerance(m):
    """Exact regulated quantity: 1 agora. Proportional maximum (rounded by the store): 1% or 10 agorot."""
    return 0.005 if m["qty"] == m["regulated_qty"] else max(0.10, 0.01 * m["max"])


def over_max(mapping, stores, price_rows):
    """Store prices above the (proportional) maximum: per chain counts and the worst examples."""
    per_chain, examples = {}, []
    for i, rows in enumerate(price_rows):
        st = stores[i]
        eilat = str(st.get("addr", "")).rsplit(",", 1)[-1].strip() == "אילת"  # the city, not a street named Eilat
        for pi, price in rows:
            m = mapping.get(pi)
            if not m:
                continue
            limit = m["max_eilat"] if eilat and m.get("max_eilat") else m["max"]
            if price > limit + tolerance(m):
                c = st["ref"].split(":")[0]
                per_chain[c] = per_chain.get(c, 0) + 1
                examples.append({"store": st["name"], "ref": st["ref"], "product": pi, "price": price, "max": limit, "over": round(price - limit, 2)})
    examples.sort(key=lambda e: -e["over"] / max(e["max"], 0.01))
    return per_chain, examples
