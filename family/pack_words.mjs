// Build-time word data for the page (run by family/site_pack.py):  node family/pack_words.mjs names.json out.json
// names.json: [product name, ...] in product-id order. out.json: {"vocab": [every distinct word of every name],
// "exact": {index: "the exact words"}, "keys": ["the product's search index keys (first 3 letters of its words)", ...]} - exact words only for the products the page's cheap tokenizer would not
// find under each of their words' first 3 letters (the index the search uses). Same normalization code as the page.
import fs from "node:fs";
const src = fs.readFileSync(new URL("./norm.js", import.meta.url), "utf8").replace(/\r\n/g, "\n").split("// ---- page ----\n")[1];
const { words, toks } = new Function(src + "\nreturn { words, toks };")();
const names = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const vocab = new Set(), exact = {}, keys = [], first = [];
names.forEach((name, i) => {
  const w = words(name);
  w.forEach((x) => { if (x.length > 1) vocab.add(x); });
  const have = new Set(toks(name).filter((t) => t.length >= 2).map((t) => t.slice(0, 3)));
  if (w.some((x) => x.length >= 2 && !have.has(x.slice(0, 3)))) {
    exact[i] = w.join(" ");
    w.forEach((x) => { if (x.length >= 2) have.add(x.slice(0, 3)); });
  }
  // the first word as the page sees it (WORDS[pi][0]) - the product's "head" key; always indexed
  const f = (w[0] || "").slice(0, 3);
  if (f.length >= 2) have.add(f);
  first.push(f);
  keys.push([...have].join(" "));  // the search index keys of this product
});
fs.writeFileSync(process.argv[3], JSON.stringify({ vocab: [...vocab].sort(), exact, keys, first }));
console.log(`words: ${vocab.size} distinct, exact words shipped for ${Object.keys(exact).length} of ${names.length} products`);
