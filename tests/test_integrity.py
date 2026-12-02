"""Synthetic tests for reading and checking the chains' price files (no network).

Run: python -m unittest tests/test_integrity.py -v
Covers: tag aliases / case / namespaces / <Product> records, gz + zip, validation (renamed price or code tag,
non-barcode codes, a big drop vs the previous file, a file declaring more items than it has), the row funnel and
duplicate rules, ChainId checks, barcode check digits, the generic-code unit rule, the outlier rule, the 7-day
fallback, gzip of old cache files, and that a branch is always identified by chain + store id.
"""
import gzip
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "family")]
import fresh_prices as F  # noqa: E402
import integrity as I  # noqa: E402


def xml(items, root="Root", item="Item", fields=("ItemCode", "ItemName", "ItemPrice", "bIsWeighted"), extra=""):
    body = "".join("<%s>%s</%s>" % (item, "".join(f"<{f}>{v}</{f}>" for f, v in zip(fields, row)), item) for row in items)
    return f"<{root}>{extra}<Items>{body}</Items></{root}>".encode("utf-8")


def rows(n, code=lambda i: f"7290{i:09d}", price="5.90"):
    return [(code(i), f"מוצר {i}", price, "0") for i in range(n)]


class Reading(unittest.TestCase):
    def test_standard_tags(self):
        r = F.read_items(ET.fromstring(xml(rows(3))))
        self.assertEqual(len(r), 3)
        self.assertEqual(r[0]["itemcode"], "7290000000000")
        self.assertEqual(r[0]["itemprice"], "5.90")

    def test_case_and_namespace(self):
        raw = b'<root xmlns="urn:x"><ITEMS><ITEM><ITEMCODE>7290000000017</ITEMCODE><ITEMPRICE>3</ITEMPRICE></ITEM></ITEMS></root>'
        r = F.read_items(ET.fromstring(raw))
        self.assertEqual((r[0]["itemcode"], r[0]["itemprice"]), ("7290000000017", "3"))

    def test_product_records_and_aliases(self):
        raw = xml(rows(2), item="Product", fields=("Barcode", "ProductName", "Price", "IsWeighted"))
        r = F.read_items(ET.fromstring(raw))
        self.assertEqual(len(r), 2)
        self.assertEqual((r[1]["itemcode"], r[1]["itemname"], r[1]["itemprice"]), ("7290000000001", "מוצר 1", "5.90"))

    def test_gz_and_zip(self):
        raw = xml(rows(2))
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as z:
            z.writestr("PriceFull.xml", raw)
        for packed in (gzip.compress(raw), zbuf.getvalue()):
            self.assertEqual(len(F.read_items(F.X.parse_xml(packed))), 2)


class Validation(unittest.TestCase):
    def test_valid(self):
        self.assertIn("valid", F.validate(F.read_items(ET.fromstring(xml(rows(300)))), previous=310))

    def test_renamed_price_tag(self):
        raw = xml(rows(300), fields=("ItemCode", "ItemName", "Cost", "bIsWeighted"))
        with self.assertRaisesRegex(F.Rejected, "numeric price"):
            F.validate(F.read_items(ET.fromstring(raw)))

    def test_renamed_code_tag(self):
        raw = xml(rows(300), fields=("Sku", "ItemName", "ItemPrice", "bIsWeighted"))
        with self.assertRaisesRegex(F.Rejected, "no <Item>"):
            F.validate(F.read_items(ET.fromstring(raw)))

    def test_codes_not_barcodes(self):
        with self.assertRaisesRegex(F.Rejected, "barcodes"):
            F.validate(F.read_items(ET.fromstring(xml(rows(300, code=lambda i: f"A{i}")))))

    def test_big_drop(self):
        with self.assertRaisesRegex(F.Rejected, "fewer"):
            F.validate(F.read_items(ET.fromstring(xml(rows(300)))), previous=1000)

    def test_declared_count(self):
        root = ET.fromstring(xml(rows(3), extra="<ItemsCount>5</ItemsCount>"))
        _, a = F.audit_file(root, "PriceFull7290027600007-001-001-20261129-0300.gz", F.read_items(root))
        self.assertEqual((a["declared"], a["raw"]), (5, 3))  # refresh() rejects declared > raw


class Funnel(unittest.TestCase):
    def audit(self, items, extra_fields=()):
        fields = ("ItemCode", "ItemName", "ItemPrice", "bIsWeighted") + tuple(extra_fields)
        root = ET.fromstring(xml(items, fields=fields))
        return F.audit_file(root, "PriceFull7290027600007-001-001-20261129-0300.gz", F.read_items(root))

    def test_every_row_explained(self):
        items = rows(5) + [("", "בלי קוד", "1", "0"), ("7290000000099", "בלי מחיר", "", "0"), ("7290000000098", "אפס", "0", "0")]
        keep, a = self.audit(items)
        self.assertEqual(len(keep), 5)
        self.assertEqual(a["unexplained"], 0)
        self.assertEqual(a["drops"], {"no_code": 1, "no_price": 1, "zero_price": 1})

    def test_duplicates(self):
        same = [("7290000000001", "א", "5", "0")] * 2
        newer = [("7290000000002", "ב", "5", "0", "2026-11-28 10:00"), ("7290000000002", "ב", "6", "0", "2026-11-29 10:00")]
        conflict = [("7290000000003", "ג", "5", "0", ""), ("7290000000003", "ג", "7", "0", "")]
        keep, a = self.audit([x + ("",) for x in same] + newer + conflict, extra_fields=("PriceUpdateDate",))
        prices = {r["itemcode"]: r["itemprice"] for r in keep}
        self.assertEqual(prices, {"7290000000001": "5", "7290000000002": "6"})  # the newer price; the conflict left out
        self.assertEqual(a["drops"], {"dup_same": 1, "dup_older": 1, "dup_conflict": 2})
        self.assertEqual(a["unexplained"], 0)

    def test_chain_check(self):
        a = {"chain_id": "7290058140886", "chain_id_file": "7290027600007"}
        with self.assertRaisesRegex(F.Rejected, "ChainId"):
            F.check_chain("shufersal", a)
        with tempfile.TemporaryDirectory() as d:
            old = F.X.CACHE
            F.X.CACHE = Path(d)
            try:
                F.check_chain("shufersal", {"chain_id": "7290027600007", "chain_id_file": "7290027600007"})  # learned
                with self.assertRaisesRegex(F.Rejected, "not shufersal"):
                    F.check_chain("shufersal", {"chain_id": "7290058140886", "chain_id_file": "7290058140886"})
            finally:
                F.X.CACHE = old

    def test_check_digit(self):
        self.assertTrue(F.gtin_ok("7290000000046"))
        self.assertFalse(F.gtin_ok("7290000000047"))
        self.assertTrue(F.gtin_ok("96385074"))


class BuildRules(unittest.TestCase):
    def test_product_key_units(self):
        kg = ["7290000001692", "תפוח אדמה", "6.9", "1", "1 קילוגרם", "1", "6.9", ""]
        bag = ["7290000001692", "תפוח אדמה", "31.9", "1", "קג", "0", "31.9", ""]
        liter = ["7290000000114", "פטריות", "39.9", "1", "ליטר 1", "1", "39.9", ""]
        self.assertEqual(I.product_key("shufersal", kg), "7290000001692")
        self.assertEqual(I.product_key("osherad", bag), "7290000001692~u")
        self.assertEqual(I.product_key("carrefour", liter), "7290000000114~u")
        self.assertEqual(I.product_key("RamiLevi", ["7290011018832", "קולה", "19.9", "1", "ליטר", "0", "", ""]), "7290011018832")
        self.assertEqual(I.product_key("victory", ["123", "פנימי", "5", "1", "", "0", "", ""]), "victory:123")

    def test_outlier_rule(self):
        products = [["7290000000001", "a"], ["7290000000002", "b"], ["7290000000003", "c"]]
        # 0: 3.45x but only 4.9 NIS apart -> not flagged; 1: 3.5x and 25 NIS -> flagged; 2: 2.5x -> not flagged
        med = {0: {"x": 2.0, "y": 6.9}, 1: {"x": 10.0, "y": 35.0}, 2: {"x": 10.0, "y": 25.0}}
        self.assertEqual(set(I.outliers(products, med)), {1})

    def test_outlier_rule_exact(self):
        products = [["7290000000001", "a"], ["7290000000002", "b"]]
        self.assertEqual(set(I.outliers(products, {0: {"x": 1.0, "y": 4.0}, 1: {"x": 2.0, "y": 8.0}})), {1})

    def test_dedupe(self):
        out, drops, conflicts = I.dedupe([[1, 5.0], [1, 5.0], [2, 3.0], [2, 4.0], [3, 1.0]])
        self.assertEqual(sorted(out), [[1, 5.0], [3, 1.0]])
        self.assertEqual((drops, conflicts), ({"dup_same": 1, "dup_conflict": 2}, [2]))

    def test_fallback_and_gzip(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d)
            (c / "victory-1-20261125.tsv").write_text("x\tא\t1\t1\t\t0\t\t", encoding="utf-8")
            (c / "victory-1-20261125.src").write_text("PriceFull.gz\tstore id in file 1", encoding="utf-8")
            (c / "victory-1-20261110.tsv").write_text("old", encoding="utf-8")
            self.assertEqual(I.find_tsv(c, "victory", "1", "20261129")[1], "20261125")  # 4 days: used
            self.assertIsNone(I.find_tsv(c, "victory", "1", "20261203"))               # 8 days: too old
            from datetime import datetime
            n, _ = I.tidy_cache(c, keep_days={"20261125"}, now=datetime(2026, 12, 20), log=lambda *a: None)
            self.assertEqual(n, 1)  # 20261110 gzipped, 20261125 kept (a build day)
            self.assertEqual(gzip.decompress((c / "victory-1-20261110.tsv.gz").read_bytes()), b"old")
            self.assertFalse((c / "victory-1-20261110.tsv").exists())
            self.assertTrue((c / "victory-1-20261125.tsv").exists())

    def test_branch_key_unique(self):
        if not (ROOT / "site" / "data" / "stores.json").exists():
            self.skipTest("no built site data in this checkout (CI / clean worktree)")
        stores = json.loads((ROOT / "site" / "data" / "stores.json").read_text(encoding="utf-8"))["stores"]
        refs = [s["ref"] for s in stores]
        self.assertTrue(all(":" in r for r in refs))
        self.assertEqual(len(refs), len(set(refs)))


class CarrefourIds(unittest.TestCase):
    """The old branch code inside Carrefour's files: accepted only with the table or the name rule."""
    T = {"mappings": {"402": {"inner": 109, "status": "reviewed"}}, "blocked": {"473": 520}}

    def test_known_new_blocked_changed(self):
        r = I.carrefour_resolve
        self.assertTrue(r(self.T, "402", "109", "", "20261130")[0])                       # in the table
        ok, note, new = r(self.T, "407", "117", "קרפור מרקט פרדס חנה (1171)", "20261130")  # new, name rule holds
        self.assertTrue(ok)
        self.assertEqual((new["inner"], new["status"]), (117, "new"))
        self.assertFalse(r(self.T, "408", "119", "קרפור מרקט (1290)", "20261130")[0])     # name has another code
        self.assertFalse(r(self.T, "473", "520", "x (5201)", "20261130")[0])               # blocked, even with a code
        self.assertIn("mapping changed", r(self.T, "402", "110", "x (1100)", "20261130")[1])

    def write(self, c, sid, inner, rows, fname=None):
        line = "{}\tx\t{}\t1\tיח\t0\t{}\tm"
        (c / f"carrefour-{sid}-20261130.tsv").write_text("\n".join(line.format(code, price, price) for code, price in rows),
                                                          encoding="utf-8")
        (c / f"carrefour-{sid}-20261130.src").write_text(f"{fname or 'PriceFull-' + sid + '.gz'}\tstore id in file {inner}",
                                                          encoding="utf-8")

    def test_shared_inner_id_compared_by_content(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d)
            base = [(str(1000 + i), "5.00") for i in range(100)]
            self.write(c, "117", 117, base)
            self.write(c, "407", 117, [(str(2000 + i), "3.00") for i in range(100)])  # a different branch: kept
            self.write(c, "119", 119, base)
            self.write(c, "408", 119, base[:99] + [("9", "1.00")])                     # 99% the same: a copy
            (c / "carrefour-408-20261127.tsv").write_text("old", encoding="utf-8")
            (c / "carrefour-408-20261127.src").write_text("f\tstore id in file 119", encoding="utf-8")
            r = I.carrefour_shared_inner(c, "20261130")
            self.assertEqual(r["rejected"], ["408"])
            self.assertEqual([p["verdict"][:4] for p in r["pairs"]], ["diff", "copy"])
            self.assertTrue((c / "carrefour-407-20261130.tsv").exists())
            self.assertTrue((c / "carrefour-117-20261130.tsv").exists())
            self.assertEqual(I.find_tsv(c, "carrefour", "408", "20261130")[1], "20261127")  # its last good file

    def test_one_file_for_two_branches_rejects_both(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d)
            self.write(c, "10", 10, [("1", "1.00")], fname="PriceFull-x-010.gz")
            self.write(c, "11", 11, [("2", "2.00")], fname="PriceFull-x-010.gz")
            self.assertEqual(I.carrefour_shared_inner(c, "20261130")["rejected"], ["10", "11"])

    def test_branch_field_and_same_time_tie(self):
        m = lambda n: F.CAR_FILE.match(n).group(1)  # noqa: E731
        self.assertEqual(m("PriceFull7290055700007-001-416-20261130-110012.gz"), "416")
        names = ["PriceFull7290055700007-001-002-20261130-051001.gz", "PriceFull7290055700007-001-001-20261130-051001.gz"]
        self.assertEqual([n for n in names if int(m(n)) == 1], names[1:])  # "-001-" in the sub-chain field is not branch 1


class Sources(unittest.TestCase):
    def test_source_tag_and_switch(self):
        import os
        self.assertEqual(I.source_of("PriceFull1.gz	store id in file 1"), "direct")
        self.assertEqual(I.source_of("PriceFull1.gz	store id in file 1 source=pc-relay"), "pc-relay")
        self.assertEqual(I.source_of("x.csv	store id in file 1 source=kaggle"), "kaggle")
        os.environ["IL_SOURCES_OFF"] = "kaggle"
        try:
            self.assertEqual(I.sources_off(), {"kaggle"})
        finally:
            del os.environ["IL_SOURCES_OFF"]


class FreshnessNotice(unittest.TestCase):
    """The site notice: only chains older than yesterday (Israel date) while others are newer, with their last date;
    excluded chains on a second line; nothing when all is current - and never a word about where the data comes from."""
    TODAY = "20261202"

    def health(self, **chains):
        base = {"shufersal": {"name": "שופרסל", "expected": 50, "stores": 50, "newest": "20261201"},
                "RamiLevi": {"name": "רמי לוי", "expected": 90, "stores": 90, "newest": "20261202"},
                "empty": {"name": "ריקה", "expected": 0, "stores": 0, "newest": None}}
        return {"data_date": "20261202", "chains": {**base, **chains}}

    def notice(self, h):
        return I.freshness_notice(h, today=self.TODAY)

    def test_yesterday_is_normal(self):
        # some chains today, the rest yesterday (they publish once a day): no notice
        self.assertEqual(self.notice(self.health(victory={"name": "ויקטורי", "expected": 70, "stores": 70, "newest": "20261201"})), [])

    def test_all_chains_yesterday_no_notice(self):
        h = self.health(RamiLevi={"name": "רמי לוי", "expected": 90, "stores": 90, "newest": "20261201"})
        self.assertEqual(self.notice(h), [])

    def test_all_on_one_older_date_no_notice(self):
        # every chain on the same date (even an old one): the page's date says it all
        h = {"chains": {"a": {"name": "א", "expected": 5, "stores": 5, "newest": "20261129"},
                        "b": {"name": "ב", "expected": 5, "stores": 5, "newest": "20261129"}}}
        self.assertEqual(self.notice(h), [])

    def test_one_chain_three_days_old(self):
        h = self.health(carrefour={"name": "קרפור", "expected": 147, "stores": 143, "newest": "20261129"})
        self.assertEqual(self.notice(h), ["מחירי חלק מהרשתות לא עודכנו היום: קרפור (עודכן לאחרונה 29.11)."
                                          " ייתכן שההשוואה מולן אינה מדויקת."])

    def test_two_stale_exact_text(self):
        h = self.health(carrefour={"name": "קרפור", "expected": 147, "stores": 143, "newest": "20261130"},
                        victory={"name": "ויקטורי", "expected": 70, "stores": 70, "newest": "20261130"})
        self.assertEqual(self.notice(h), ["מחירי חלק מהרשתות לא עודכנו היום: קרפור (עודכן לאחרונה 30.11), ויקטורי (30.11)."
                                          " ייתכן שההשוואה מולן אינה מדויקת."])

    def test_excluded_second_line(self):
        keshet = {"name": "קשת טעמים", "expected": 2, "stores": 0, "newest": None}
        self.assertEqual(self.notice(self.health(Keshet=keshet)), ["לא נכללו בהשוואה: קשת טעמים."])
        h = self.health(Keshet=keshet, carrefour={"name": "קרפור", "expected": 147, "stores": 143, "newest": "20261129"},
                        old={"name": "ישנה", "expected": 5, "stores": 5, "newest": "20261120"})
        self.assertEqual(self.notice(h), ["מחירי חלק מהרשתות לא עודכנו היום: קרפור (עודכן לאחרונה 29.11). ייתכן שההשוואה מולן אינה מדויקת.",
                                          "לא נכללו בהשוואה: קשת טעמים, ישנה."])

    def test_live_case_02_12(self):
        # the live data of 02.12 at 02:52: half the chains on 02.12, half on 01.12 - only Keshet's line
        chains = {f"c{i}": {"name": f"רשת {i}", "expected": 9, "stores": 9, "newest": "20261202" if i % 2 else "20261201"} for i in range(16)}
        chains["Keshet"] = {"name": "קשת טעמים", "expected": 2, "stores": 0, "newest": None}
        self.assertEqual(self.notice({"chains": chains}), ["לא נכללו בהשוואה: קשת טעמים."])

    def test_israel_today_format(self):
        self.assertRegex(I.israel_today(), r"^20[0-9]{6}$")

    def test_no_internals(self):
        h = self.health(carrefour={"name": "קרפור", "expected": 147, "stores": 143, "newest": "20261129"},
                        x={"name": "x", "expected": 3, "stores": 0, "newest": None})
        text = " ".join(self.notice(h))
        for word in ("מחשב", "ענן", "ישראל", "Kaggle", "relay", "ממסר", "מקור", "שרת"):
            self.assertNotIn(word, text)

    def test_old_notice_gone_and_page_uses_health(self):
        src = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")
        for old in ("עדכון חלקי", "המחשב בבית", "מהענן", "מחוץ לישראל"):
            self.assertNotIn(old, src)
        self.assertIn("HEALTH.notice", src)


class DataStamp(unittest.TestCase):
    """"עודכן" = when the data was built, in Israel time (the runner's clock is UTC)."""
    def test_utc_build_shown_in_israel_time(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "family"))
        import daily_page as D
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "data").mkdir()
            (Path(d) / "data" / "health.json").write_text('{"generated": "2026-12-02T00:52+00:00"}', encoding="utf-8")
            old, D.SITE = D.SITE, Path(d)
            try:
                self.assertEqual(D.data_stamp(), "02.12.2026 02:52")
            finally:
                D.SITE = old


class KaggleCredit(unittest.TestCase):
    """The site names Kaggle (CC BY-NC-SA) only on days its data is on the site; otherwise no source text at all."""
    def test_shown_only_with_kaggle_data(self):
        direct = [{"ref": "shufersal:1", "src": "direct"}, {"ref": "carrefour:2", "src": "pc-relay"}, {"ref": "x:3"}]
        self.assertEqual(I.kaggle_credit(direct), "")
        self.assertEqual(I.kaggle_credit([]), "")
        line = I.kaggle_credit(direct + [{"ref": "victory:5", "src": "kaggle"}])
        for must in ("israeli-supermarkets-2024", "erlichsefi", "Kaggle", "creativecommons.org/licenses/by-nc-sa/3.0/igo", "באותו רישיון"):
            self.assertIn(must, line)

    def test_page_has_no_fixed_source_text(self):
        src = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")
        for gone in ("מקורות ורישיון", "חלק מהמחירים: <a", "data.gov.il)"):
            self.assertNotIn(gone, src)
        self.assertIn("{credit}", src)


if __name__ == "__main__":
    unittest.main()


class PageSecurity(unittest.TestCase):
    """SEC10/11 static rules (the browser check is ops/xss_check.mjs, run by the pipeline before every publish)."""
    SRC = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")

    def test_csp_no_inline_or_third_party_scripts(self):
        self.assertIn('http-equiv="Content-Security-Policy"', self.SRC)
        self.assertIn("script-src 'self';", self.SRC)
        self.assertIn('<script src="app.js?v=', self.SRC)
        for gone in ("cdnjs.cloudflare.com", "fonts.googleapis.com", "fonts.gstatic.com", 'SEARCH_JS + """'):
            self.assertNotIn(gone, self.SRC)

    def test_untrusted_text_is_escaped(self):
        self.assertIn('"\'": "&#39;"', self.SRC)              # esc() covers quotes and backticks too
        self.assertIn('"ברקוד " + esc(', self.SRC)            # the product code from data
        self.assertIn("Number.isFinite(la)", self.SRC)        # coordinates into links: numbers only

    def test_no_control_characters_in_sources(self):
        bad = []
        for pat in ("family/*.py", "ops/*.py", "ops/*.mjs", "tests/*.py", ".github/workflows/*.yml", "app.py"):
            for f in ROOT.glob(pat):
                b = f.read_bytes()
                if any(c in b for c in (b"\x08", b"\x00", b"\x0c")):
                    bad.append(f.name)
        self.assertEqual(bad, [])                                # e.g. a "\b" that became a backspace character

    def test_vendored_leaflet_matches_cdnjs_sri(self):
        import base64, hashlib
        sri = {"leaflet.min.js": "puJW3E/qXDqYp9IfhAI54BJ", "leaflet.min.css": "h9FcoyWjHcOcmEVkxOfTLnm"}
        for f, prefix in sri.items():
            got = base64.b64encode(hashlib.sha512((ROOT / "family" / "static" / "leaflet" / f).read_bytes()).digest()).decode()
            self.assertTrue(got.startswith(prefix), f)
