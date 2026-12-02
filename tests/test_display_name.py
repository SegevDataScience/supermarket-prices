"""Product names for display (family/display_name.py): real bad names from the chains' price files."""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "family")]
from display_name import JS, clean  # noqa: E402

# (name as published by a chain, what the page shows)
REAL = [
    ("במבה מאנצ`צ`דר אסם{80ג.", "במבה מאנצ'צ'דר אסם 80 גרם"),
    ("אפונה וגזר}סנפרוסט {800ג`", "אפונה וגזר סנפרוסט 800 גרם"),
    ("כיפלי בטעם בצל 70 גר`תלמה", "כיפלי בטעם בצל 70 גרם תלמה"),
    ("אקונומיקה סמיכה סנו 4 ליטר ז`אוול", "אקונומיקה סמיכה סנו 4 ליטר ז'אוול"),
    ("סלמי בסגנון איטלקי דק דק (120 גר`)יחיע", "סלמי בסגנון איטלקי דק דק (120 גרם) יחיע"),
    ("אורז בסגנון פרסי עגול]סוגת[", "אורז בסגנון פרסי עגול סוגת"),
    ("קטשופ לחיץ}היינץ{700גרם כשל\"פ", "קטשופ לחיץ היינץ 700 גרם כשל\"פ"),
    ("תה ויסוצקי קלאסיק 100 שקיקים[קופסה ירוקה]", "תה ויסוצקי קלאסיק 100 שקיקים קופסה ירוקה"),
    ("וודקה בלוגה נובל, 700 מ''ל", "וודקה בלוגה נובל, 700 מ\"ל"),
    ("רוטב צ''ילי מתוק 370 ג' קנור", "רוטב צ'ילי מתוק 370 גרם קנור"),
    ("צלחות גדולות =1 קילו= 66 יח' =ר. שמאי= כשל''פ עד''ח", "צלחות גדולות 1 קילו 66 יח' ר. שמאי כשל\"פ עד\"ח"),
    ("גל גילוח סירייס 200מל", "גל גילוח סירייס 200 מ\"ל"),
    ("חט.שוקולד בוטנים39ג ריסז", "חט.שוקולד בוטנים 39 גרם ריסז"),
    ("פיטנס פירות 16*375גרם 2019 N9", "פיטנס פירות 16*375 גרם 2019 N9"),
    ("קינדר דליס }עוגות{ מארז 10יח", "קינדר דליס עוגות מארז 10 יח"),
    ("גאמפ ענבים 1.5 ליטר-", "גאמפ ענבים 1.5 ליטר"),
    ("בירה גינס פחית 440 מ\"ל.", "בירה גינס פחית 440 מ\"ל"),
    ("ברקן , קלאסיק אמרלד ריזלינג", "ברקן, קלאסיק אמרלד ריזלינג"),
    ("חרוזית ענק .עדה חרדית .  275 גרם", "חרוזית ענק. עדה חרדית. 275 גרם"),
    (".תחבושות טופ-פד סופר", "תחבושות טופ-פד סופר"),
    ("-XXL סוכריות סמרטיז עדשים צבעוני 130 ג", "XXL סוכריות סמרטיז עדשים צבעוני 130 גרם"),
]
# already clean: unchanged (brand "גד", percentages, multipacks, abbreviations with a dot)
CLEAN = ["בולגרית פרוסות 5% גד 250 גרם", "חלב 3% תנובה 1 ליטר", "מים 6*1.5 ליטר", "ש.חלב עם אגוזים 100 גרם", "קוטג' 5% 250 גרם"]


class DisplayName(unittest.TestCase):
    def test_real_bad_names(self):
        for raw, want in REAL:
            self.assertEqual(clean(raw), want, raw)

    def test_clean_names_unchanged(self):
        for n in CLEAN:
            self.assertEqual(clean(n), n)
        self.assertEqual(clean(""), "")

    def test_idempotent(self):
        for raw, want in REAL:
            self.assertEqual(clean(want), want)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_page_js_same_as_python(self):
        names = [r for r, _ in REAL] + CLEAN
        code = JS + f"\nprocess.stdout.write(JSON.stringify({json.dumps(names, ensure_ascii=False)}.map(dn)));"
        out = subprocess.run(["node", "-e", code], capture_output=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        self.assertEqual(json.loads(out.stdout.decode("utf-8")), [clean(n) for n in names])

    def test_page_uses_it_for_display_only(self):
        page = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")
        self.assertTrue("display_name.JS" in page)
        # matching keeps the raw name: sizes, variants and words read PRODUCTS[..][1], never dn()
        for raw_use in ("VARIANT.test(PRODUCTS[ref][1])", "pct(PRODUCTS[k][1])", "amount(PRODUCTS[pi][1])"):
            self.assertTrue(raw_use in page, raw_use)


if __name__ == "__main__":
    unittest.main()
