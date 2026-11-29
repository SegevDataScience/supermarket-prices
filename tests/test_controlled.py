"""Tests for the price-controlled products (family/controlled.py) - no network: a saved copy of the source response.

Run: python -m unittest tests/test_controlled.py -v
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "family"))
import controlled as C  # noqa: E402

FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "controlled_prices_source.json").read_text(encoding="utf-8"))
RECORDS = FIXTURE["records"]


def fetcher(records=RECORDS):
    return lambda: (records, "https://data.gov.il/dataset/" + C.DATASET, "2026-11-01")


def failing():
    raise ConnectionError("blocked")


class Parsing(unittest.TestCase):
    def test_current_is_the_newest_date(self):
        current, history = C.parse(RECORDS)
        self.assertEqual(len(current), 22)
        self.assertEqual(len(history), 394)
        eggs = current["ביצי מאכל - גודל גדול (L)"]
        self.assertEqual((eggs["date"], eggs["max_price"]), ("2026-11-01", 14.54))

    def test_missing_fields(self):
        with self.assertRaisesRegex(C.SourceProblem, "fields missing"):
            C.parse([{"product": "x", "price": 1}])
        with self.assertRaisesRegex(C.SourceProblem, "no records"):
            C.parse([])


class Updating(unittest.TestCase):
    def test_first_fetch_and_change_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "controlled_prices.json"
            doc, problem, _ = C.update(path, fetcher(), now=datetime(2026, 11, 29))
            self.assertIsNone(problem)
            self.assertEqual(len(doc["products"]), 22)
            changed = [dict(r) for r in RECORDS]
            for r in changed:
                if r["product"].strip() == "ביצי מאכל - גודל גדול (L)" and r["update date"] == "01/11/2026":
                    r["update date"], r["consumers price includes VAT"] = "01/12/2026", 14.99
            doc2, problem2, new = C.update(path, fetcher(changed), now=datetime(2026, 12, 1))
            self.assertIsNone(problem2)
            self.assertEqual(new, [{"product": "ביצי מאכל - גודל גדול (L)", "old": 14.54, "new": 14.99, "date": "2026-12-01", "seen": "2026-12-01"}])
            self.assertEqual(doc2["changes"], new)

    def test_unreachable_keeps_last_good(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "controlled_prices.json"
            C.update(path, fetcher(), now=datetime(2026, 11, 29))
            doc, problem, _ = C.update(path, failing, now=datetime(2026, 11, 30))
            self.assertIn("blocked", problem)
            self.assertEqual(len(doc["products"]), 22)        # the last good list
            self.assertEqual(doc["stale_since"], "2026-11-30T00:00")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["fetched_at"], "2026-11-29T00:00")  # file untouched

    def test_structure_change_keeps_last_good(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "controlled_prices.json"
            C.update(path, fetcher(), now=datetime(2026, 11, 29))
            few = [r for r in RECORDS if "ביצ" in r["product"]]           # 3 of 22 products: a > 30% drop
            doc, problem, _ = C.update(path, fetcher(few))
            self.assertIn("last good list had 22", problem)
            renamed = [{"name": r["product"], "price": r["consumers price includes VAT"]} for r in RECORDS]
            doc, problem, _ = C.update(path, fetcher(renamed))
            self.assertIn("fields missing", problem)
            self.assertEqual(len(doc["products"]), 22)

    def test_no_previous_list_and_unreachable(self):
        with tempfile.TemporaryDirectory() as d:
            doc, problem, _ = C.update(Path(d) / "x.json", failing)
            self.assertIsNone(doc)  # nothing invented
            self.assertIn("blocked", problem)


class Mapping(unittest.TestCase):
    def setUp(self):
        current, _ = C.parse(RECORDS)
        self.doc = {"products": list(current.values())}

    def mapped(self, rows):
        m, _, _ = C.map_products(self.doc, rows)
        return m

    def test_proportional(self):
        rows = [["1", "ביצים 18 יח L פיקוח", 0], ["2", "12 ביצי משק טריות L", 0], ["3", "ביצים 4 יח L", 0],
                ["4", "גיל קטן 3% תנובה 125 מ\"ל", 0], ["5", "גבינה לבנה 5% תנובה 2*850 גרם", 0],
                ["6", "גבינת עמק 28% במשקל", 1], ["7", "גבינה צהובה עמק 28% 200 גרם", 0]]
        m = self.mapped(rows)
        self.assertAlmostEqual(m[0]["max"], round(14.54 * 1.5, 2))   # 18 eggs
        self.assertAlmostEqual(m[1]["max"], 14.54)                    # the regulated 12
        self.assertNotIn(2, m)                                        # 4 eggs: under 50%
        self.assertAlmostEqual(m[3]["max"], round(1.78 * 125 / 200, 2))
        self.assertAlmostEqual(m[4]["max"], round(5.87 * 1700 / 250, 2))  # a multipack
        self.assertAlmostEqual(m[5]["max"], 52.85)                    # by weight: per kg
        self.assertNotIn(6, m)                                        # 200 g of a 1 kg regulated cheese: not controlled

    def test_not_the_regulated_product(self):
        rows = [["1", "חלב מועשר יוטבתה בבקבוק 3% 1 ליטר", 0], ["2", "דבש אשל 500 גרם", 0], ["3", "פיסטוק במלח", 1],
                ["4", "שמנת חמוצה טבעית 15% שומן 180 גרם PRESIDENT", 0], ["5", "מלח שולחן מעולה 500 גרם", 0]]
        self.assertEqual(self.mapped(rows), {})  # salt is not proportional: only the regulated 1 kg

    def test_unmapped_are_reported(self):
        _, unmapped, _ = C.map_products(self.doc, [])
        names = {u["product"] for u in unmapped}
        self.assertIn("לחם לבן", names)          # regulated weight not in the dataset
        self.assertIn("גבינה לבנה 5%", names)    # nothing in an empty catalogue

    def test_over_max_eilat_and_tolerance(self):
        m = {0: {"max": 14.54, "max_eilat": 12.32, "qty": 12, "regulated_qty": 12},
             1: {"max": 11.02, "max_eilat": None, "qty": 1500, "regulated_qty": 1000}}
        stores = [{"name": "א", "ref": "shufersal:1", "addr": "הרצל 1, אילת"},
                  {"name": "ב", "ref": "shufersal:2", "addr": "אח\"י אילת 5, חיפה"}]
        per_chain, ex = C.over_max(m, stores, [[[0, 13.0], [1, 11.10]], [[0, 13.0], [1, 11.12]]])
        # Eilat: 13.00 > 12.32 -> over; Haifa (a street named Eilat): 13.00 <= 14.54; 11.10 / 11.12 within max(1%, 0.10) of 11.02
        self.assertEqual(per_chain, {"shufersal": 1})
        self.assertEqual(ex[0]["ref"], "shufersal:1")


if __name__ == "__main__":
    unittest.main()
