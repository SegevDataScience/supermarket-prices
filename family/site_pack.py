"""Pack the built site data (site/data, made by build_regions.py) into the small published format (site/d).

    python family/site_pack.py [site/data] [site/d]        (also called by daily_page.py --publish)

The published format - only what a visitor's area needs, every file content-hashed (cached for good by the browser;
a daily update changes only the files whose content changed):
  d/manifest.json                 the only file without a hash: date, totals, newest date per chain, and the hashed
                                  names of the region tiles, product shards and small files. No list of branches.
  d/t/<tile>.<hash>.json          branches in a 0.1 x 0.1 degree tile (~11 x 9 km): short arrays, each with the hash of
                                  its price file and its source (direct / pc-relay / kaggle). Delivery services: tile "dl"; branches with no location: the tile of
                                  their town centre.
  d/c/<chain>.<hash>.json         a chain's base price list: [n, product id deltas (sorted)..., prices in agorot...]
                                  (the most common price of each product among the chain's branches)
  d/p/<hash>.json                 one branch: ["<base64 bitmap: which base products it sells>", [base index delta,
                                  price in agorot, ...] where its price differs from the base] - a few KB
  d/vocab.<hash>.json             every distinct word of the product names (the page's spelling help)
  d/ns/<s>.<hash>.json            product rows, each product ONCE: [code kind, name, weighted, chains, brand, odd,
                                  exact words?]; ids follow (first word's key, name), shard s = ids s*1024 .. s*1024+1023.
                                  code kind (all the matching needs of the barcode): 0 barcode, 1 a chain's internal
                                  code ("chain:code"), 2 a general produce / deli code (7290000...)
  d/bc/<s>.<hash>.json            the barcodes / codes of shard s, same order - loaded only to show or save them
                                  (product detail, Excel, saved choices): ~30% of the row bytes a big list would read
  d/k/<bucket>.<hash>.json        search keys (first 3 letters of a word; bucket = crc32(key) % 64), ids only:
                                  {key: [head start, head count, id deltas...]} - "head" = the products whose name starts
                                  with the key (one block of ids). The page loads an item's head block first and the rest
                                  only when no head product fits ("head-first", same results as loading everything).
  d/places.<hash>.json            localities [name, code, lat, lon, streets hash]; d/streets/<code>.<hash>.json
  d/health.<hash>.json, d/ctrl.<hash>.json (controlled prices by product id), d/refs.<hash>.json
Nothing personal; no file lists all branches or all files.
"""
import base64
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path

TILE = 0.1
SHARD_N = 1024                  # products per name shard (ids in (first search key, name) order); few, larger files:
                                # a 147-item list read ~1,000 shards of 128 - ~13 s of request queueing on a phone
BUCKETS = 64                    # key files (ids only), filed by crc32(search key): a search loads only its words' files
KIND = {"store": 0, "convenience": 1, "delivery": 2}


def code_kind(key):
    """What the page's matching needs to know about a product's barcode (see d/ns above)."""
    k = str(key)
    return 1 if ":" in k else 2 if k.startswith("7290000") else 0


def h(b):
    return hashlib.sha256(b).hexdigest()[:12]


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def tile_of(la, lo):
    return f"{math.floor(la / TILE)}_{math.floor(lo / TILE)}"


def delta_code(ids):
    out, last = [], -1
    for x in ids:
        out.append(x - last)
        last = x
    return out


def pack(src, dst):
    src, dst = Path(src), Path(dst)
    tmp = dst.with_name(dst.name + ".build")
    shutil.rmtree(tmp, ignore_errors=True)
    for sub in ("t", "p", "ns", "bc", "k", "c", "streets"):
        (tmp / sub).mkdir(parents=True)
    rd = lambda n: json.loads((src / n).read_text(encoding="utf-8"))  # noqa: E731
    meta, products, places = rd("stores.json"), rd("products.json"), rd("places.json")
    files = {}

    def put(rel, obj):
        b = dump(obj)
        name = rel.format(h=h(b))
        (tmp / name).write_bytes(b)
        return name

    # word data, computed once here with the page's own normalization code (family/norm.js, run by Node): the
    # vocabulary, and the exact words of the few products the page's cheap index would not find
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "names.json").write_text(json.dumps([r[1] for r in products], ensure_ascii=False), encoding="utf-8")
        subprocess.run(["node", str(Path(__file__).resolve().parent / "pack_words.mjs"), str(Path(td) / "names.json"),
                        str(Path(td) / "words.json")], check=True, capture_output=True)
        wd = json.loads((Path(td) / "words.json").read_text(encoding="utf-8"))
    files["vocab"] = put("vocab.{h}.json", wd["vocab"])
    exact = {int(k): v for k, v in wd["exact"].items()}

    # products, names stored ONCE: ids follow the order (first search key, name), so the products whose name starts
    # with a word sit next to each other (a search loads those first - "head-first", see the page's needRows()).
    # row = [key, name, weighted, chains, brand, odd flag, exact words or 0]; shard s = ids s*SHARD_N .. +SHARD_N-1
    rows_of = {}
    for pi, row in enumerate(products):
        rows_of[pi] = [code_kind(row[0])] + (list(row) + [0, 0])[1:5] + [row[5] if len(row) > 5 else 0] + ([exact[pi]] if pi in exact else [])
    first_key = {pi: wd["first"][pi] for pi in range(len(products))}  # the first word as the page sees it (WORDS[0])
    order = sorted(range(len(products)), key=lambda pi: (first_key[pi], str(products[pi][1]), str(products[pi][0])))
    new_id = {pi: i for i, pi in enumerate(order)}
    shard_files = [put(f"ns/{s}.{{h}}.json", [rows_of[pi] for pi in order[s * SHARD_N:(s + 1) * SHARD_N]])
                   for s in range((len(order) + SHARD_N - 1) // SHARD_N)]
    code_files = [put(f"bc/{s}.{{h}}.json", [str(products[pi][0]) for pi in order[s * SHARD_N:(s + 1) * SHARD_N]])
                  for s in range((len(order) + SHARD_N - 1) // SHARD_N)]
    # key files (ids only): {search key: [head start, head count, id deltas...]} - "head" = the products whose first
    # search key is this key (one block of ids); the deltas list every product that has the key anywhere
    head = {}
    for i, pi in enumerate(order):
        k = first_key[pi]
        if k:
            s0, n0 = head.get(k, (i, 0))
            head[k] = (s0, n0 + 1)
    kfiles = [defaultdict(list) for _ in range(BUCKETS)]
    for pi in range(len(products)):
        for k in wd["keys"][pi].split():
            kfiles[zlib.crc32(k.encode("utf-8")) % BUCKETS][k].append(new_id[pi])
    key_files = []
    for i, b in enumerate(kfiles):
        out = {}
        for k, ids in sorted(b.items()):
            s0, n0 = head.get(k, (0, 0))
            out[k] = [s0, n0] + delta_code(sorted(ids))
        key_files.append(put(f"k/{i}.{{h}}.json", out))

    # places + streets
    centre = {p["n"]: (p["la"], p["lo"]) for p in places}
    prow = []
    for p in places:
        sh = None
        sf = src / "streets" / f"{p.get('c')}.json"
        if p.get("c") and sf.exists():
            b = sf.read_bytes()
            sh = h(b)
            (tmp / "streets" / f"{p['c']}.{sh}.json").write_bytes(b)
        prow.append([p["n"], p.get("c"), p["la"], p["lo"], sh])
    files["places"] = put("places.{h}.json", prow)

    # chain base price lists: every product any branch of the chain sells, at its most common price
    branch_prices, votes = [], defaultdict(lambda: defaultdict(Counter))
    for i, st in enumerate(meta["stores"]):
        chain = st["ref"].split(":")[0]
        pr = {new_id[pi]: round(price * 100) for pi, price in json.loads((src / "s" / f"{i}.json").read_text(encoding="utf-8"))}
        branch_prices.append(pr)
        for pid, a in pr.items():
            votes[chain][pid][a] += 1
    bases, base_files = {}, {}
    for chain, v in sorted(votes.items()):
        ids = sorted(v)
        prices = [v[pid].most_common(1)[0][0] for pid in ids]
        bases[chain] = (ids, {pid: (j, prices[j]) for j, pid in enumerate(ids)})
        base_files[chain] = put(f"c/{chain}.{{h}}.json", [len(ids)] + delta_code(ids) + prices)

    # branches -> tiles; each branch's file: which base products it sells + where its price differs
    tiles, chains_newest, n_branches = {}, {}, 0
    for i, st in enumerate(meta["stores"]):
        chain = st["ref"].split(":")[0]
        ids, at = bases[chain]
        bits = bytearray((len(ids) + 7) // 8)
        diff, last = [], -1
        for pid, a in sorted(branch_prices[i].items(), key=lambda x: at[x[0]][0]):
            j, base_price = at[pid]
            bits[j >> 3] |= 1 << (j & 7)
            if a != base_price:
                diff += [j - last, a]
                last = j
        pname = put("p/{h}.json", [base64.b64encode(bytes(bits)).decode(), diff])
        kind = st.get("kind", "store")
        if kind == "delivery":
            key = "dl"
        elif st.get("la") is not None:
            key = tile_of(st["la"], st["lo"])
        else:
            town = str(st.get("addr", "")).split(",")[-1].strip()
            key = tile_of(*centre[town]) if town in centre else "nx"
        chain = st["ref"].split(":")[0]
        chains_newest[chain] = max(chains_newest.get(chain, ""), st.get("date", ""))
        tiles.setdefault(key, []).append([st["ref"], st["name"], KIND.get(kind, 0), st.get("addr", ""), st.get("la"),
                                          st.get("lo"), 1 if st.get("approx") else 0, st.get("date", ""),
                                          1 if st.get("fallback") else 0, pname[2:-5], st.get("src", "direct")])
        n_branches += kind != "delivery"
    tile_files = {k: put(f"t/{k}.{{h}}.json", v) for k, v in sorted(tiles.items())}

    # small files
    if (src / "health.json").exists():
        files["health"] = put("health.{h}.json", rd("health.json"))
    if (src / "controlled.json").exists():
        files["ctrl"] = put("ctrl.{h}.json", {str(new_id[int(k)]): v for k, v in rd("controlled.json").items() if int(k) in new_id})
    if (src / "refs.json").exists():  # query -> product index: remapped to the stable ids
        files["refs"] = put("refs.{h}.json", {k: [new_id[v], wd["keys"][v].split()[0]] for k, v in rd("refs.json").items()
                                              if v in new_id and wd["keys"][v]})

    manifest = {"v": 3, "date": meta["date"], "tile": TILE, "shard_n": SHARD_N, "buckets": BUCKETS, "keys": key_files,
                "totals": {"places": len(places), "branches": n_branches}, "chains": chains_newest,
                "files": files, "tiles": tile_files, "shards": shard_files, "codes": code_files, "bases": base_files}
    (tmp / "manifest.json").write_bytes(dump(manifest))
    old = dst.with_name(dst.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if dst.exists():
        dst.replace(old)
    tmp.replace(dst)
    shutil.rmtree(old, ignore_errors=True)
    return manifest


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    m = pack(sys.argv[1] if len(sys.argv) > 1 else root / "site" / "data", sys.argv[2] if len(sys.argv) > 2 else root / "site" / "d")
    print(f"packed: {len(m['tiles'])} tiles, {len(m['shards'])} product shards, {m['totals']}")
