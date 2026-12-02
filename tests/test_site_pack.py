"""The published data format (family/site_pack.py): barcodes live apart from the product rows."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "family")]
import site_pack  # noqa: E402

PAGE = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")


class CodeKind(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(site_pack.code_kind("7290000066318"), 2)       # general produce / deli code
        self.assertEqual(site_pack.code_kind("7290004131074"), 0)       # a normal barcode
        self.assertEqual(site_pack.code_kind("7290000066318~u"), 2)
        self.assertEqual(site_pack.code_kind("7290004131074~u"), 0)
        self.assertEqual(site_pack.code_kind("shufersal:123"), 1)       # a chain's internal code
        self.assertEqual(site_pack.code_kind(12345), 0)

    def test_matching_reads_the_kind_not_the_barcode(self):
        # the matcher's three uses of the code: chain-internal / produce codes, from row[0] = code kind
        self.assertIn("const generic = (pi) => PRODUCTS[pi][0] === 1 || PRODUCTS[pi][0] === 2;", PAGE)
        self.assertIn("(CH(pi) < 2 || PRODUCTS[pi][0] === 1)", PAGE)
        self.assertIn("(weighed && p[pi][0] !== 1)", PAGE)
        # no string work on row[0] anywhere (it is a number now; barcodes come from CODES, loaded on demand)
        self.assertIsNone(re.search(r"String\(\s*(PRODUCTS|p)\[[^\]]+\]\[0\]\s*\)", PAGE))

    def test_codes_published_and_loaded_on_demand(self):
        src = (ROOT / "family" / "site_pack.py").read_text(encoding="utf-8")
        self.assertIn('"codes": code_files', src)
        self.assertIn("async function ensureCodes(ids)", PAGE)


if __name__ == "__main__":
    unittest.main()
