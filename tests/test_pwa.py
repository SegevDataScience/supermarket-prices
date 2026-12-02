"""The installable app (family/pwa.py) and the app shell of the page (site-v2 UI)."""
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "family")]
import pwa  # noqa: E402

PAGE = (ROOT / "family" / "daily_page.py").read_text(encoding="utf-8")


class Pwa(unittest.TestCase):
    def test_png_is_valid(self):
        b = pwa.png(32)
        self.assertEqual(b[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", b[16:24])
        self.assertEqual((w, h), (32, 32))
        idat = b[b.index(b"IDAT") + 4:b.index(b"IEND") - 8]
        self.assertEqual(len(zlib.decompress(idat)), 32 * (1 + 32 * 4))

    def test_manifest(self):
        m = pwa.manifest()
        self.assertEqual((m["lang"], m["dir"], m["display"]), ("he", "rtl", "standalone"))
        sizes = {i["sizes"] for i in m["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        self.assertTrue(any(i.get("purpose") == "maskable" for i in m["icons"]))

    def test_service_worker_same_origin_only(self):
        self.assertIn("u.origin !== location.origin", pwa.SW)
        self.assertNotIn("http://", pwa.SW)
        self.assertNotIn("https://", pwa.SW)

    def test_data_files_pass_through_online(self):
        # online, data files never go through the worker's cache (a big search reads ~1,300 of them)
        self.assertIn("if (!self.navigator.onLine) e.respondWith(fromData(r)); return;", pwa.SW)
        self.assertNotIn("c.put(req", pwa.SW)

    def test_write(self):
        with tempfile.TemporaryDirectory() as d:
            orig = pwa.png
            pwa.png = lambda size, mask=False: orig(16, mask)  # keep the test light
            try:
                pwa.write(Path(d), "abc123")
            finally:
                pwa.png = orig
            self.assertIn('"abc123"', (Path(d) / "sw.js").read_text(encoding="utf-8"))
            for f in ("manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/maskable-512.png", "icons/icon.svg"):
                self.assertTrue((Path(d) / f).exists(), f)


class AppShell(unittest.TestCase):
    """The page structure the accessibility check relies on."""
    def test_shell(self):
        for s in ('<link rel=manifest href="manifest.webmanifest">', "manifest-src 'self'; worker-src 'self'", "class=topbar",
                  "aria-controls=where", "class=actionbar", "<button id=go", "class=segmented", "id=announce class=sr-only aria-live=polite",
                  'id=savings', "<html lang=he dir=rtl>"):
            self.assertIn(s, PAGE, s)

    def test_no_emoji_in_main_ui(self):
        for e in ("🛒", "🏆", "💰", "🏪", "📋", "🥇"):
            self.assertNotIn(e, PAGE, e)


if __name__ == "__main__":
    unittest.main()
