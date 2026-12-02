"""The installable-app files of the family page (site-v2): written by daily_page.write_assets().

    site/manifest.webmanifest   Hebrew name, RTL, standalone, theme colours, icons
    site/icons/                 icon.svg + PNG 192/512 + a maskable 512 - drawn here (no binary files in the repo)
    site/sw.js                  service worker: keeps the app shell (page, app.js, manifest, icons) and the
                                content-hashed data files (d/..., never change under their name) of the last search,
                                so it works offline. Online, data files pass straight to the browser's own cache (a
                                search can read ~1,300 of them; going through the worker's cache made that ~25 s
                                slower). The page and d/manifest.json are network-first, the saved copy only offline.
Same origin only (CSP: worker-src / manifest-src 'self'); never caches map tiles or anything from another site.
"""
import json
import math
import struct
import zlib

ACCENT = (13, 122, 92)        # #0d7a5c - the page's accent colour
NAME, SHORT = "איפה הכי זול לקנות", "הכי זול"
# the cart of the page's icon sprite (24-unit box): line segments + two wheels
CART = [((3, 4), (5, 4)), ((5, 4), (7.4, 15.2)), ((7.4, 15.2), (18.3, 15.2)), ((18.3, 15.2), (20, 8)), ((20, 8), (6.2, 8))]
WHEELS = [((9, 20), 1.7), ((17, 20), 1.7)]
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="5.5" fill="#0d7a5c"/>'
       '<g transform="translate(3.6 3.2) scale(.7)" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" '
       'stroke-linejoin="round"><path d="M3 4h2l2.4 11.2h10.9L20 8H6.2"/><circle cx="9" cy="20" r="1.4" fill="#fff"/>'
       '<circle cx="17" cy="20" r="1.4" fill="#fff"/></g></svg>')


def _seg_dist(px, py, a, b):
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def png(size, maskable=False):
    """A square PNG: accent background (rounded unless maskable), white cart in the middle (the maskable one keeps the
    cart inside the central safe zone)."""
    glyph = 0.56 if maskable else 0.7           # share of the icon the 24-unit cart box takes
    scale = size * glyph / 24
    off_x, off_y = (size - 24 * scale) / 2, (size - 24 * scale) / 2 - scale * 0.6
    half = 1.25 * scale                          # half the stroke width
    radius = 0 if maskable else size * 0.22
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            # background (rounded corners: coverage by distance to the corner circle)
            cx = min(max(x + .5, radius), size - radius)
            cy = min(max(y + .5, radius), size - radius)
            bg = 1.0 if radius == 0 else max(0.0, min(1.0, radius - math.hypot(x + .5 - cx, y + .5 - cy) + .5))
            ux, uy = (x + .5 - off_x) / scale, (y + .5 - off_y) / scale
            d = min(_seg_dist(ux, uy, a, b) for a, b in CART) * scale
            cov = max(0.0, min(1.0, half - d + .5))
            for (wx, wy), r in WHEELS:
                cov = max(cov, max(0.0, min(1.0, r * scale - math.hypot(ux - wx, uy - wy) * scale + .5)))
            col = [round(c * (1 - cov) + 255 * cov) for c in ACCENT]
            row += bytes(col + [round(255 * bg)])
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def manifest():
    return {"name": NAME, "short_name": SHORT, "description": "השוואת מחירי סל קניות בין הסופרמרקטים הקרובים",
            "lang": "he", "dir": "rtl", "start_url": "./", "scope": "./", "display": "standalone",
            "background_color": "#f5f6f2", "theme_color": "#0d7a5c",
            "icons": [{"src": "icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
                      {"src": "icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                      {"src": "icons/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}


SW = r"""// service worker of the family page (family/pwa.py) - version __V__
const V = "__V__", SHELL = "shell-" + V, DATA = "data-v1", KEEP = 2500;
const SHELL_FILES = ["./", "app.js?v=" + V, "manifest.webmanifest", "icons/icon-192.png", "icons/icon.svg"];
// content-hashed data files never change under their name: from the phone first
const immutable = (p) => (p.includes("/d/") && !p.endsWith("/d/manifest.json")) || p.includes("/lib/") || p.includes("/icons/");
self.addEventListener("install", (e) => { e.waitUntil(caches.open(SHELL).then((c) => c.addAll(SHELL_FILES)).then(() => self.skipWaiting())); });
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith("shell-") && k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
async function trim(c) { const ks = await c.keys(); for (const k of ks.slice(0, Math.max(0, ks.length - KEEP))) await c.delete(k); }
// offline only: the data files saved after the last search (online they never pass through here)
async function fromData(req) {
  const hit = await (await caches.open(DATA)).match(req);
  return hit || fetch(req);
}
self.addEventListener("fetch", (e) => {
  const r = e.request;
  if (r.method !== "GET") return;
  const u = new URL(r.url);
  if (u.origin !== location.origin) return;            // map tiles, other sites: the browser as usual
  if (immutable(u.pathname)) { if (!self.navigator.onLine) e.respondWith(fromData(r)); return; }   // online: the browser's cache
  const nav = r.mode === "navigate";
  e.respondWith(fetch(r).then((res) => {               // the page, app.js, d/manifest.json: today's when online
    if (res.ok && (nav || u.pathname.endsWith("/app.js") || u.pathname.endsWith("/d/manifest.json"))) {
      const copy = res.clone(); caches.open(SHELL).then((c) => c.put(nav ? "./" : r, copy));
    }
    return res;
  }).catch(async () => (await caches.match(nav ? "./" : r)) || Response.error()));
});
// after a search the page lists the data files it used: keep them for offline use (most come from the browser cache)
self.addEventListener("message", (e) => {
  const urls = (e.data && Array.isArray(e.data.keep) ? e.data.keep : []).filter((x) => typeof x === "string").slice(0, 400);
  e.waitUntil((async () => { const c = await caches.open(DATA);
    for (const x of urls) { const u = new URL(x, location.href); if (u.origin !== location.origin || !immutable(u.pathname)) continue;
      if (!(await c.match(u.href))) { try { const res = await fetch(u.href); if (res.ok) await c.put(u.href, res); } catch {} } }
    trim(c); })());
});
"""


def write(site, version):
    (site / "icons").mkdir(parents=True, exist_ok=True)
    (site / "icons" / "icon.svg").write_text(SVG, encoding="utf-8")
    for name, size, mask in (("icon-192.png", 192, False), ("icon-512.png", 512, False), ("maskable-512.png", 512, True)):
        (site / "icons" / name).write_bytes(png(size, mask))
    (site / "manifest.webmanifest").write_text(json.dumps(manifest(), ensure_ascii=False, indent=1), encoding="utf-8")
    (site / "sw.js").write_text(SW.replace("__V__", version), encoding="utf-8", newline="\n")
