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


class Sources(unittest.TestCase):
    """Source priority (relay today/yesterday > Kaggle gated > last good) and Kaggle's completeness gate."""
    HEAD = "file_name,storeid,chainid,itemcode,itemname,itemprice,quantity,unitofmeasure,bisweighted,unitofmeasureprice,manufacturename\n"

    def kaggle_csv(self, d, priced, empty, day="20261201"):
        rows = [f"PriceFull7290700100008-000-205-{day}-000328.gz.xml,205,7290700100008,1,a,5.90,1,u,0,1,m"]
        rows += [f",,,{100 + i},x,{'' if i < empty else '3.50'},1,u,0,1,m" for i in range(priced + empty - 1)]
        f = Path(d) / "k.csv"
        f.write_text(self.HEAD + "\n".join(rows) + "\n", encoding="utf-8")
        return f

    def test_completeness_gate(self):
        import sources as S
        with tempfile.TemporaryDirectory() as d:
            # 20% empty prices (what Kaggle does today): nothing written, counted
            c = S.import_chain("hazihinam", self.kaggle_csv(d, 80, 20), d, "20261201", {}, {})
            self.assertEqual((c["completeness"]["gate"], c["accepted"]), ("fail", 0))
            self.assertEqual(c["dropped_rows"]["kaggle_non_numeric_price"], 20)
            self.assertFalse(list(Path(d).glob("*.tsv")))
            # complete file: written
            c = S.import_chain("hazihinam", self.kaggle_csv(d, 100, 0), d, "20261201", {}, {})
            self.assertEqual((c["completeness"]["gate"], c["accepted"]), ("pass", 1))
            # complete on its own, but the relay had 10% more rows for the same branch/day: Kaggle lost rows -> fail
            for f in Path(d).glob("hazihinam-*"):
                f.unlink()
            c = S.import_chain("hazihinam", self.kaggle_csv(d, 100, 0), d, "20261201", {}, {}, {("205", "20261201"): 110})
            self.assertEqual((c["completeness"]["gate"], c["completeness"]["with_relay_reference"], c["accepted"]), ("fail", 1, 0))

    def run_merge(self, d, relay_age, kaggle_ok=True):
        import sources as S
        cache, work, rel = Path(d) / "cache", Path(d) / "work", Path(d) / "rel"
        for x in (cache, work, rel):
            x.mkdir()
        for chain in ("carrefour", "victory", "hazihinam"):  # one relay branch per chain
            (rel / f"{chain}-1-20261201.tsv").write_text("1\ta\t5.90\t1\tu\t0\t1\tm", encoding="utf-8")
            (rel / f"{chain}-1-20261201.date").write_text("20261201", encoding="utf-8")
            (rel / f"{chain}-1-20261201.src").write_text("f\tok source=pc-relay", encoding="utf-8")
        # yesterday's Kaggle-sourced Carrefour branch 9, restored from history: must not survive as "last good"
        (cache / "carrefour-9-20261130.tsv").write_text("x", encoding="utf-8")
        (cache / "carrefour-9-20261130.src").write_text("f\tok source=kaggle (restored from history)", encoding="utf-8")
        called = []

        class Issues:
            def set(self, *a):
                pass
        orig = S.newest_relay, S.kaggle_meta, S.cross_check, S.fetch
        S.newest_relay = lambda store, day, tmp, max_back=7: (("relay-2026-12-01", relay_age, rel) if relay_age is not None and max_back
                                                              else (None, None, None))
        S.kaggle_meta = lambda: called.append("meta") or {"lastUpdated": datetime.now(timezone.utc).isoformat(), "currentVersionNumber": 9}
        S.cross_check = lambda *a: (1.0, 1000, {"chains": []})
        S.fetch = lambda path, dest: Path(dest).write_text(self.HEAD.replace("\n", "") + "\n", encoding="utf-8")
        try:
            return S.merge(cache, work, "20261201", None, lambda *a: None, Issues()), called, cache
        finally:
            S.newest_relay, S.kaggle_meta, S.cross_check, S.fetch = orig

    def test_fresh_relay_wins_and_kaggle_is_not_asked(self):
        with tempfile.TemporaryDirectory() as d:
            rep, called, cache = self.run_merge(d, relay_age=0)
            self.assertEqual(rep["used"]["carrefour"], "pc-relay 2026-12-01")
            self.assertIn("skipped", rep["kaggle"])
            self.assertEqual(called, [])
            self.assertTrue((cache / "hazihinam-1-20261201.tsv").exists())
            self.assertFalse((cache / "carrefour-9-20261130.tsv").exists())   # Kaggle leftover dropped
            self.assertEqual(rep["used"]["mahsaniashuk"], "last good data (<= 7 days) or excluded")

    def test_branch_missing_today_keeps_its_older_relay_file(self):
        import sources as S
        with tempfile.TemporaryDirectory() as d:
            cache, old = Path(d) / "cache", Path(d) / "old"
            cache.mkdir(); old.mkdir()
            (cache / "carrefour-1-20261201.tsv").write_text("today", encoding="utf-8")
            for sid in ("1", "33"):  # yesterday's relay had branch 1 and 33; today's has only 1
                for ext in (".tsv", ".date", ".src"):
                    (old / f"carrefour-{sid}-20261130{ext}").write_text("y", encoding="utf-8")
            self.assertEqual(S.fill_gaps(old, cache, ["carrefour"]), {"carrefour": 1})
            self.assertTrue((cache / "carrefour-33-20261130.tsv").exists())
            self.assertFalse((cache / "carrefour-1-20261130.tsv").exists())      # today's file is newer: kept alone

    def test_old_relay_asks_kaggle_then_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            rep, called, cache = self.run_merge(d, relay_age=3)
            self.assertIn("meta", called)                                       # (b) tried first
            self.assertEqual(rep["used"]["victory"], "pc-relay 2026-12-01 (3 days old)")   # Kaggle had nothing -> (c)


class RelayLight(unittest.TestCase):
    """The PC relay stays light: catch-up runs wait for an idle PC, low battery skips, the 06:30 window."""
    def test_catch_up_window(self):
        import light as L
        d = datetime(2026, 12, 2)
        self.assertFalse(L.is_catch_up(d.replace(hour=6, minute=30)))
        self.assertFalse(L.is_catch_up(d.replace(hour=7, minute=10)))
        self.assertTrue(L.is_catch_up(d.replace(hour=8, minute=0)))
        self.assertTrue(L.is_catch_up(d.replace(hour=6, minute=0)))

    def test_battery(self):
        import light as L
        self.assertTrue(L.low_battery(False, 29))
        self.assertFalse(L.low_battery(False, 30))
        self.assertFalse(L.low_battery(True, 5))      # on AC power
        self.assertFalse(L.low_battery(False, None))  # unknown

    def test_wait_idle(self):
        import light as L
        seq = iter([10, 100, 400])
        slept = []
        self.assertTrue(L.wait_idle(300, 600, 60, idle=lambda: next(seq), sleep=slept.append))
        self.assertEqual(len(slept), 2)
        self.assertFalse(L.wait_idle(300, 120, 60, idle=lambda: 0, sleep=lambda s: None))


class Schedule(unittest.TestCase):
    def test_early_run_does_not_count_as_the_day(self):
        # 02.12.2026: a scheduled event delivered at 00:12 UTC (before the chains publish) must not make the backups skip
        with tempfile.TemporaryDirectory() as d:
            s = P.LocalStore(d)
            P.heartbeat(s, "actions", True, "20261202", scheduled=True, full_day=False)
            self.assertFalse(P.done_today(s))
            hb, _ = s.get_control("heartbeat.json")
            self.assertEqual(list(hb["scheduled_days"].values()), [True])     # still a scheduled success for the cutover
            P.heartbeat(s, "actions", True, "20261202", scheduled=True, full_day=True)
            self.assertTrue(P.done_today(s))

    """Backup cron times skip once today succeeded; cutover counts consecutive days with a scheduled success."""
    def test_skip_and_cutover_days(self):
        with tempfile.TemporaryDirectory() as d:
            s = P.LocalStore(d)
            self.assertFalse(P.done_today(s))
            P.heartbeat(s, "actions", True, "20261201")                   # a manual run: backups still run
            self.assertFalse(P.done_today(s))
            P.heartbeat(s, "actions", False, None, scheduled=True)
            self.assertFalse(P.done_today(s))
            P.heartbeat(s, "actions", True, "20261201", scheduled=True)   # a backup time succeeded the same day
            self.assertTrue(P.done_today(s))
            hb, _ = s.get_control("heartbeat.json")
            self.assertEqual(list(hb["scheduled_days"].values()), [True])
            P.heartbeat(s, "actions", False, None, scheduled=True)  # a later failure doesn't undo the day's success
            hb, _ = s.get_control("heartbeat.json")
            self.assertEqual(list(hb["scheduled_days"].values()), [True])
        R = P.cutover_ready
        self.assertTrue(R({"scheduled_days": {"20261201": True, "20261202": True}}, "20261202"))
        self.assertTrue(R({"scheduled_days": {"20261201": True, "20261202": True}}, "20261203"))
        self.assertFalse(R({"scheduled_days": {"20261201": True, "20261202": True}}, "20261205"))   # stale
        self.assertFalse(R({"scheduled_days": {"20261201": True, "20261203": True}}, "20261203"))   # a gap
        self.assertFalse(R({"scheduled_days": {"20261201": True, "20261202": False}}, "20261202"))
        self.assertFalse(R({"scheduled_days": {"20261202": True}}, "20261202"))
        self.assertFalse(R({}, "20261202"))


class Acceptance(unittest.TestCase):
    def test_all_pass_only_with_every_fact(self):
        import acceptance as A
        now = datetime(2026, 12, 3, 9, tzinfo=timezone.utc)
        f = {"now": now, "privacy_ci": "success", "pages_branch": "absent", "site_v2": "merged", "history_for": "20261203",
             "heartbeat": {"last_ok": {"runner": "actions", "at": "2026-12-03T06:10:00+00:00"}},
             "relay_heartbeat": {"at": "2026-12-03T06:36:08+02:00", "ok": True},
             "flags": {"cutover": "done", "pc_cleanup": "done", "old_task_disabled": True},
             "cleanup_log": {"deleted": [{"path": "x", "bytes": 1}], "after": []},
             "health": {"data_date": "20261203", "chains": {"keshet": {"stores": 0}, "shufersal": {"stores": 40}},
                        "not_publishing": {"keshet": {}}},
             "open_issues": ["Daily status", "Carrefour: new branch-ID mappings to review"],
             "security": {"at": "2026-12-01", "items": {i: {"ok": True, "evidence": "x"} for i, _ in A.SEC_ITEMS}}}
        self.assertTrue(all(ok for *_, ok, _ in A.evaluate(f)))
        self.assertFalse(all(ok for *_, ok, _ in A.evaluate({**f, "security": {"items": {"SEC1": {"ok": True}}}})))  # unaudited items fail
        for k, v in (("site_v2", "not merged (3 commits ahead)"), ("open_issues", ["Stale data: Victory"]), ("open_issues", None),
                     ("cleanup_log", {"after": [{"path": "y", "bytes": 5}]}), ("pages_branch", "present"), ("health", {})):
            bad = {**f, k: v}
            self.assertFalse(all(ok for *_, ok, _ in A.evaluate(bad)), k)
        self.assertFalse(all(ok for *_, ok, _ in A.evaluate({})))   # nothing known: nothing passes


class SiteGate(unittest.TestCase):
    def test_targets(self):
        import site_gate as G
        good = {"p1": {"click_to_results_ms": 900, "click_immediately_ms": 2500, "total_downloaded_kb": 1900},
                "p3": {"to_picker_ms": 2500, "results_after_picker_ms": 150, "radius_change_ms": 80},
                "p4": {"results_ms": 1500, "heap_mb": 30}, "site": {"gzip_mb": 11.5}}
        ui = {"axe_serious": 0, "small_targets": 0, "focus_missing": 0, "picker_trap_ok": 1, "reflow_overflow": 0}
        a11y = [97, 96, 98]
        ok, rows = G.evaluate([good] * 3, [92, 95, 91], a11y, ui)
        self.assertTrue(ok, rows)
        slow = {**good, "p1": {**good["p1"], "click_to_results_ms": 1630}}           # today's P1a: 1.63 s
        self.assertFalse(G.evaluate([slow] * 3, [92] * 3, a11y, ui)[0])
        self.assertFalse(G.evaluate([good] * 3, [92, None, 95], a11y, ui)[0])        # a missing Lighthouse run fails
        self.assertFalse(G.evaluate([good, good, {}], [92] * 3, a11y, ui)[0])        # a crashed speed run fails
        self.assertFalse(G.evaluate([good] * 2, [92] * 2, a11y[:2], ui)[0])          # fewer than 3 runs fails
        self.assertTrue(G.evaluate([good, slow, good], [92] * 3, a11y, ui)[0])       # median of 3
        self.assertFalse(G.evaluate([good] * 3, [92] * 3, [94, 94, 96], ui)[0])      # accessibility below 95
        self.assertFalse(G.evaluate([good] * 3, [92] * 3, a11y, {**ui, "axe_serious": 1})[0])
        self.assertFalse(G.evaluate([good] * 3, [92] * 3, a11y, {**ui, "picker_trap_ok": 0})[0])
        self.assertFalse(G.evaluate([good] * 3, [92] * 3, a11y, None)[0])           # no accessibility check = fail


class WorkflowRules(unittest.TestCase):
    """SEC6, enforced by CI: minimal permissions per job, actions pinned to a full commit SHA, no pull_request_target,
    no ${{ }} expression inside a run: script (values go through env:), no set -x."""
    def test_every_workflow(self):
        import re
        bad = []
        for f in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            t = f.read_text(encoding="utf-8")
            if not re.search(r"^permissions: \{\}", t, re.M):
                bad.append(f"{f.name}: top-level permissions not {{}}")
            jobs = t[t.index("\njobs:"):]
            for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\n((?:    .*\n|\s*\n)+)", jobs, re.M):
                if not re.search(r"^    permissions:", m.group(2), re.M):
                    bad.append(f"{f.name}: job {m.group(1)} has no permissions")
            for u in re.findall(r"uses: ([^\s#]+)", t):
                if not u.startswith("./") and not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u):
                    bad.append(f"{f.name}: not pinned to a SHA: {u}")
            if "pull_request_target" in t:
                bad.append(f"{f.name}: pull_request_target")
            if re.search(r"^\s*set -x", t, re.M):
                bad.append(f"{f.name}: set -x")
            lines = t.split("\n")
            for i, line in enumerate(lines):
                m = re.match(r"^(\s*)(?:- )?run: (.*)$", line)
                if not m:
                    continue
                ind = len(m.group(1))
                body = [m.group(2)] + [l for l in _block(lines, i + 1, ind)]
                if any("${{" in b for b in body):
                    bad.append(f"{f.name}:{i + 1}: expression inside run:")
        self.assertEqual(bad, [])


def _block(lines, start, ind):
    for l in lines[start:]:
        if l.strip() and len(l) - len(l.lstrip()) <= ind:
            return
        yield l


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
            # written one branch at a time (the PC relay's memory): a row group per branch, branch table in the metadata
            import pyarrow.parquet as pq
            md = pq.read_metadata(d / "a.parquet")
            self.assertEqual((md.num_row_groups, md.num_rows, a["rows"]), (2, 4, 4))
            self.assertEqual(sorted(H._meta(d / "a.parquet")["branches"]), ["shufersal:1", "shufersal:2"])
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
