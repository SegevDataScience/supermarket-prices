// Product-name normalization: the ONE copy, used by the page (inlined by daily_page.py) and by the site packer
// (family/pack_words.mjs, run with Node at build time) - so the build and the browser always agree.
// Everything below the "page" line is inlined into the page as is.
// ---- page ----
  const FIN = { "ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ" };   // final letters -> regular (one pass)
  const N = (s) => String(s || "").toLowerCase().replace(/["'״׳`.,()\-*\/+%!?:;]/g, " ")
    .replace(/[ךםןףץ]/g, (c) => FIN[c]).replace(/\s+/g, " ").trim();
  const PCT_RE = /(\d+(?:\.\d+)?)%/;
  // the same rules in the same order; each group runs only when its characters are in the text (most names: none)
  function prep(text) {
    let s = String(text || "");
    if (/[׳`’‘״“”]/.test(s)) s = s.replace(/[׳`’‘]/g, "'").replace(/[״“”]/g, '"');
    if (s.includes("'")) s = s.replace(/([גזצ])'(?=[א-ת])/g, "$1");  // צ'יפס = ציפס (the geresh inside a word would split it in two)
    if (/\d/.test(s)) s = s.replace(/([א-ת])(\d)/g, "$1 $2").replace(/(\d)([א-ת])/g, "$1 $2")  // "קוטג5" -> "קוטג 5"
      .replace(/(\d),(\d)/g, "$1.$2")
      .replace(/(\d)\s*(?:%|אחוזים|אחוזי|אחוז)(?![א-ת])/g, "$1%");
    if (s.includes("חצי")) s = s.replace(/(?<!\d\s*)ליטר\s+וחצי/g, "1.5 ליטר").replace(/חצי\s+ליטר/g, "0.5 ליטר")
      .replace(/(?<!\d\s*)(?:קילו|ק"?ג)\s+וחצי/g, '1.5 ק"ג').replace(/חצי\s+(?:קילו|ק"?ג)/g, '0.5 ק"ג');
    if (s.includes("תפו")) s = s.replace(/תפוחי\s+אדמה|תפו"?א(?![א-ת])/g, "תפוח אדמה");  // potatoes: one spelling (the חלב/חלבי rule keeps תפוחי apart)
    return s;
  }
  const pct = (text) => { const m = prep(text).match(PCT_RE); return m ? parseFloat(m[1]) : null; };
  // a cheap tokenizer (one regex pass) for the product index; pack_words.mjs checks it finds every product
  // under each of its exact words' first 3 letters, and ships the exact words where it would not
  const TOK_RE = /[א-תa-z]+|\d+/g;
  const toks = (name) => (String(name).toLowerCase().replace(/[׳`'’‘]/g, "").match(TOK_RE) || []).map((w) => w.replace(/[ךםןףץ]/g, (c) => FIN[c]));
  const words = (name) => N(prep(name).replace(/\d+(?:\.\d+)?%/g, " ")).split(" ");
