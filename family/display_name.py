"""Readable product names for display only (site-v2): the chains' price files carry names like
"אפונה וגזר}סנפרוסט {800ג`" or "וודקה בלוגה נובל, 700 מ''ל". clean() tidies such a name for display; the original
name stays in the data and is the only one used for matching (search words, sizes, variants).

The page shows names with the same rules in JavaScript (JS below, put into the page by daily_page.py): storing a
cleaned copy of the ~29,000 names that change would add ~0.2 MB gzip to a site at its 12 MB limit (target S4).
tests/test_display_name.py runs both on real bad names and requires the same output.
"""
import re

HEB = "א-ת"
_STRAY = re.compile(r"[{}\[\]|\\~^_=]")                                  # separators some chains use: -> space
_ACRONYM = re.compile(rf"''(?=[{HEB}](?![{HEB}]))")                        # מ''ל -> מ"ל, כשל''פ -> כשל"פ
_GLUED = re.compile(rf"([{HEB}])(\d)")                                     # קלוי100ג -> קלוי 100ג
_GRAM_WORD = re.compile(rf"(\d)\s*(?:גרם|גר|ג)'(?=[{HEB}])")               # 70 גר'תלמה -> 70 גרם תלמה
_GRAM = re.compile(rf"(\d)\s*(?:גרם|גר|ג)'?(?![{HEB}\"'])")                # 800ג / 210 גר' -> 800 גרם
_ML = re.compile(rf"(\d)\s*(?:מ\"ל|מל)(?![{HEB}])")                        # 200מל -> 200 מ"ל
_KG = re.compile(rf"(\d)\s*(?:ק\"ג|קג)(?![{HEB}])")                        # 1קג -> 1 ק"ג
_LITRE = re.compile(rf"(\d)\s*(?:ליטר|ל)(?![{HEB}\"'])")                   # 1.5ל -> 1.5 ליטר
_UNITS = re.compile(rf"(\d)(יח)")                                          # 10יח -> 10 יח
_DUP = re.compile(r"([.,!?\-])\1+")                                        # ,, .. -- -> one
_SP_BEFORE = re.compile(r"\s+([.,])(?=\s|$)")                              # "לחם ." -> "לחם."
_SP_DOT_WORD = re.compile(rf"\s([.,])(?=[{HEB}])")                         # "ענק .עדה" -> "ענק. עדה"
_EDGE = re.compile(r"^[\s.,\-–]+|[\s.,\-–]+$")


def clean(name):
    s = str(name or "")
    s = s.replace("`", "'")                    # a backtick is a geresh typed wrong: ז`אוול -> ז'אוול
    s = _ACRONYM.sub('"', s).replace("''", "'")
    s = _STRAY.sub(" ", s)
    s = _GLUED.sub(r"\1 \2", s)
    s = _GRAM_WORD.sub(r"\1 גרם ", s)
    s = _GRAM.sub(r"\1 גרם", s)
    s = _ML.sub(r'\1 מ"ל', s)
    s = _KG.sub(r'\1 ק"ג', s)
    s = _LITRE.sub(r"\1 ליטר", s)
    s = _UNITS.sub(r"\1 \2", s)
    s = _DUP.sub(r"\1", s)
    s = _SP_DOT_WORD.sub(r"\1 ", s)
    s = _SP_BEFORE.sub(r"\1", s)
    s = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", s))
    s = re.sub(rf"\)(?=[{HEB}])", ") ", s)
    s = re.sub(r"\s+", " ", s)
    s = _EDGE.sub("", s)
    return s or str(name or "")


# the same rules for the page (keep in step with clean() above; the test compares them)
JS = r"""const dn = (() => {
  const H = "\u05d0-\u05ea", R = (p) => new RegExp(p, "g"), S = String.raw;
  const rules = [[/`/g, "'"], [R(S`''(?=[${H}](?![${H}]))`), '"'], [/''/g, "'"], [/[{}\[\]|\\~^_=]/g, " "],
    [R(S`([${H}])(\d)`), "$1 $2"], [R(S`(\d)\s*(?:גרם|גר|ג)'(?=[${H}])`), "$1 גרם "], [R(S`(\d)\s*(?:גרם|גר|ג)'?(?![${H}"'])`), "$1 גרם"],
    [R(S`(\d)\s*(?:מ"ל|מל)(?![${H}])`), '$1 מ"ל'], [R(S`(\d)\s*(?:ק"ג|קג)(?![${H}])`), '$1 ק"ג'], [R(S`(\d)\s*(?:ליטר|ל)(?![${H}"'])`), "$1 ליטר"],
    [/(\d)(יח)/g, "$1 $2"], [/([.,!?\-])\1+/g, "$1"], [R(S`\s([.,])(?=[${H}])`), "$1 "], [/\s+([.,])(?=\s|$)/g, "$1"],
    [/\s+\)/g, ")"], [/\(\s+/g, "("], [R(S`\)(?=[${H}])`), ") "], [/\s+/g, " "], [/^[\s.,\-\u2013]+|[\s.,\-\u2013]+$/g, ""]];
  const cache = new Map();
  return (name) => { const k = String(name ?? ""); let v = cache.get(k);
    if (v === undefined) { v = rules.reduce((s, [re, to]) => s.replace(re, to), k) || k; if (cache.size < 5000) cache.set(k, v); } return v; };
})();
"""
