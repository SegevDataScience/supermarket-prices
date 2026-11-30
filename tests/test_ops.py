"""Tests for the headless pipeline's pieces (ops/): lock, heartbeat, watchdog rules, privacy check, history.

Run: python -m unittest tests/test_ops.py -v      (needs pyarrow, from requirements.txt)
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "ops"), str(ROOT / "family")]
import history as H  # noqa: E402
import pipeline as P  # noqa: E402
import privacy_check  # noqa: E402
import watchdog as W  # noqa: E402

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class Lock(unittest.TestCase):
    def test_one_run_at_a_time_and_stale_lock(self):
        with tempfile.TemporaryDirectory() as d:
            s, log = P.LocalStore(d), lambda *a: None
            self.assertTrue(P.acquire(s, "vm", "vm-1", log))
            self.assertFalse(P.acquire(s, "actions", "act-1", log))   # held
            P.release(s, "vm-1")
            self.assertTrue(P.acquire(s, "actions", "act-1", log))
            lock, sha = s.get_control("lock.json")
            lock["since"] = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
            s.put_control("lock.json", lock, sha)
            self.assertTrue(P.acquire(s, "vm", "vm-2", log))           # stale after 5 h

    def test_compare_and_swap(self):
        with tempfile.TemporaryDirectory() as d:
            s = P.LocalStore(d)
            s.put_control("x.json", {"a": 1}, None)
            _, sha = s.get_control("x.json")
            s.put_control("x.json", {"a": 2}, sha)
            with self.assertRaises(P.Conflict):
                s.put_control("x.json", {"a": 3}, sha)                 # someone changed it since

    def test_heartbeat_keeps_last_ok(self):
        with tempfile.TemporaryDirectory() as d:
            s = P.LocalStore(d)
            P.heartbeat(s, "vm", True, "2026-11-30")
            P.heartbeat(s, "vm", False, None)
            hb, _ = s.get_control("heartbeat.json")
            self.assertFalse(hb["vm"]["ok"])
            self.assertIn("vm_last_ok", hb)
            self.assertEqual(hb["last_ok"]["data_date"], "2026-11-30")


class Watchdog(unittest.TestCase):
    def hb(self, vm_h, last_h):
        at = lambda h: (NOW - timedelta(hours=h)).isoformat()  # noqa: E731
        return {"vm_last_ok": at(vm_h), "last_ok": {"at": at(last_h)}}

    def test_rules(self):
        self.assertEqual(W.decide(self.hb(3, 3), NOW)[:3], (False, False, False))     # all well
        self.assertEqual(W.decide(self.hb(30, 30), NOW)[:3], (True, True, False))     # VM down: fallback
        self.assertEqual(W.decide(self.hb(30, 5), NOW)[:3], (True, False, False))     # fallback already ran today
        self.assertEqual(W.decide(self.hb(120, 100), NOW)[:3], (True, True, True))    # nothing for 4 days
        self.assertEqual(W.decide({}, NOW)[:3], (True, True, True))                   # never ran


class Privacy(unittest.TestCase):
    def test_planted_files_are_caught(self):
        with tempfile.TemporaryDirectory() as d:
            site = Path(d)
            (site / "data").mkdir()
            (site / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            (site / "data" / "stores.json").write_text("{}", encoding="utf-8")
            self.assertEqual(privacy_check.scan(site), [])
            (site / "lists.json").write_text("[]", encoding="utf-8")
            (site / "data" / "build.log").write_text("x", encoding="utf-8")
            (site / "data" / "x.json").write_text('{"t": "ghp_' + "a" * 36 + '"}', encoding="utf-8")
            bad = privacy_check.scan(site)
            self.assertEqual(len(bad), 3, bad)

    def test_base64_bitmap_is_not_a_key(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "p.json").write_text('["xY/9' + "AIza" + "b" * 35 + '+Qw==",[]]', encoding="utf-8")
            self.assertEqual(privacy_check.scan(d), [])


class NotPublishing(unittest.TestCase):
    def test_stops_and_returns_once(self):
        class Iss:
            def __init__(self): self.calls = []
            def set(self, t, o, b=""): self.calls.append((t, o))
        with tempfile.TemporaryDirectory() as d:
            s, i = P.LocalStore(d), Iss()
            P.not_publishing_changes(s, ["Keshet"], i)                     # stopped: stale issue closed, once
            self.assertEqual(i.calls, [("Stale data: Keshet", False)])
            i.calls.clear(); P.not_publishing_changes(s, ["Keshet"], i)    # still stopped: nothing new
            self.assertEqual(i.calls, [])
            P.not_publishing_changes(s, [], i)                             # back: one-time notice (open + close)
            self.assertEqual(i.calls, [("Chain publishing again: Keshet", True), ("Chain publishing again: Keshet", False)])
            i.calls.clear()
            P.health_issues({"chains": {"Keshet": {"stale": True, "expected": 2}}}, d, i, {"Keshet"})
            self.assertFalse(any(t == "Stale data: Keshet" for t, _ in i.calls))  # no open-ended stale issue


class RelayCleanup(unittest.TestCase):
    def test_only_old_and_consumed_bundles_go(self):
        with tempfile.TemporaryDirectory() as d:
            s, f = P.LocalStore(d), Path(d) / "x.parquet"
            f.write_bytes(b"PAR1")
            for tag in ("relay-2026-11-20", "relay-2026-11-21", "relay-2026-11-29"):
                s.put_asset(tag, "relay.parquet", f)
            s.put_asset("history-2026-11", "delta-20261120.parquet", f)       # 20.11 is in the history, 21.11 is not
            done = P.relay_cleanup(s, "20261130", lambda *a: None)
            self.assertEqual([x["release"] for x in done], ["relay-2026-11-20"])
            self.assertEqual(s.list_tags("relay-"), ["relay-2026-11-21", "relay-2026-11-29"])  # unconsumed / recent kept


class UploadGuard(unittest.TestCase):
    def test_planted_secret_aborts_the_upload(self):
        import tarfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            site = d / "site"
            (site / "d").mkdir(parents=True)
            (site / "index.html").write_text("<html></html>", encoding="utf-8")
            (site / "d" / "x.json").write_text('{"k": "github_pat_' + "A" * 50 + '"}', encoding="utf-8")
            with tarfile.open(d / "site.tar.gz", "w:gz") as t:
                t.add(site, arcname=".")
            s = P.LocalStore(d / "store")
            with self.assertRaises(privacy_check.PrivacyError):
                s.put_asset("state", "site.tar.gz", d / "site.tar.gz")
            self.assertEqual(s.list_assets("state"), [])  # nothing uploaded
            (d / "run.log").write_text("token ghp_" + "b" * 36, encoding="utf-8")
            with self.assertRaises(privacy_check.PrivacyError):
                s.put_asset("logs", "run.log", d / "run.log")
            (d / "lists.json").write_text("[]", encoding="utf-8")
            with tarfile.open(d / "site2.tar.gz", "w:gz") as t:
                t.add(d / "lists.json", arcname="lists.json")
            with self.assertRaises(privacy_check.PrivacyError):
                s.put_asset("state", "site2.tar.gz", d / "site2.tar.gz")


class History(unittest.TestCase):
    def test_snapshot_delta_apply_restore(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            c = d / "cache"
            c.mkdir()

            def put(sid, day, lines, inner=None):
                (c / f"shufersal-{sid}-{day}.tsv").write_text("\n".join(lines), encoding="utf-8")
                (c / f"shufersal-{sid}-{day}.date").write_text(day, encoding="utf-8")
                (c / f"shufersal-{sid}-{day}.src").write_text(f"PriceFull-{sid}-{day}.gz\tstore id in file {inner or sid}", encoding="utf-8")
            row = lambda code, price: "\t".join([code, "מוצר " + code, price, "1", "יח", "0", price, "x"])  # noqa: E731
            put("1", "20261130", [row("111", "5.00"), row("222", "7.90"), row("222", "7.90")])
            put("2", "20261130", [row("333", "3.00")])
            a = H.snapshot(c, ["shufersal:1", "shufersal:2"], "20261130", d / "a.parquet")
            H.save_registry(a["registry"], d / "reg.parquet")
            put("1", "20261201", [row("111", "5.50"), row("222", "7.90"), row("444", "1.00")])  # changed, gone, new
            b = H.snapshot(c, ["shufersal:1", "shufersal:2"], "20261201", d / "b.parquet", registry=d / "reg.parquet")
            self.assertEqual(b["new_vars"], 1)                                                  # only "מוצר 444"
            st = H.delta(d / "a.parquet", d / "b.parquet", d / "delta.parquet", b["registry"].new)
            self.assertEqual((st["upserts"], st["deletes"]), (2, 1))  # 111 changed, 444 new; the 2nd 222 gone
            H.apply(d / "a.parquet", [d / "delta.parquet"], d / "r.parquet")
            self.assertEqual(H.rows_of(d / "r.parquet"), H.rows_of(d / "b.parquet"))
            out = d / "restored"
            self.assertEqual(H.to_cache(d / "r.parquet", out), 2)
            self.assertIn("store id in file 1", (out / "shufersal-1-20261201.src").read_text(encoding="utf-8"))
            self.assertEqual((out / "shufersal-2-20261130.tsv").read_text(encoding="utf-8"), row("333", "3.00"))
            self.assertEqual((H.agorot("12.9"), H.agorot("7"), H.agorot(""), H.money(1290)), (1290, 700, None, "12.90"))


if __name__ == "__main__":
    unittest.main()
