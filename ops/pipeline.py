"""The daily pipeline, headless (Linux VM, GitHub Actions fallback, or the PC) - no .bat, no AI.

    python ops/pipeline.py --runner vm      --work /var/tmp/run/work      (the VM, from ops/vm/run.sh)
    python ops/pipeline.py --runner actions --work $RUNNER_TEMP/work      (fallback when the VM is silent > 24 h)
    python ops/pipeline.py --runner pc      --work %TEMP%\\prices-work     (the PC fallback; same output)
    add --store-dir DIR to use a local folder instead of the private repo (tests / dry runs), --no-publish to stop
    before publishing, --from-cache DAY to rebuild from restored files without downloading.

Steps (every step logged; any failure -> the run fails, the site keeps its last good data, an issue is opened):
  1. lock          one run at a time across VM and Actions (control/lock.json in the private repo, compare-and-swap)
  2. restore       state files, the last snapshot (the 7-day fallback files) and the live site, from the private repo
  3. build         family/build_regions.py (downloads, integrity controls, health.json; fails on a fatal control)
  4. page          family/daily_page.py --publish (the page always opens blank: no lists)
  5. privacy       ops/privacy_check.py on the site folder
  6. history       today's snapshot; delta vs the last one (monthly full on the first run of a month) -> Releases
  7. publish       site bundle -> release "state", then the Pages deploy workflow is started
  8. save          state files back; heartbeat; open/close issues; unlock
Nothing is kept outside --work; the caller deletes it.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "ops"), str(ROOT / "family")]
import gh_issue  # noqa: E402
import history as H  # noqa: E402
import privacy_check  # noqa: E402

ISRAEL_ONLY = ["carrefour", "victory", "mahsaniashuk", "hazihinam"]  # blocked from abroad (geo-test 2026-11-29)
WORK_STATE = ["controlled_prices.json", "health-last.json", "geocode_ui.json", "geocode_approx.json",
              "regions-places.json", "regions-streets.json"]  # allow-list: nothing personal is ever saved
CACHE_STATE_GLOBS = ["geocode.json", "chainid-*.json", "stores-*-*.json"]
STATE_TAG = "state"  # release: state.tar.gz, snapshot(.items).parquet, registry.parquet (all variant ids), site.tar.gz
LOCK_STALE_H = 5


# ---------------- where the private data lives ----------------
class LocalStore:
    """The private repo's layout in a local folder: releases/<tag>/<asset>, control/<name>."""

    def __init__(self, root):
        self.root = Path(root)

    def get_asset(self, tag, name, dest):
        p = self.root / "releases" / tag / name
        if not p.exists():
            return False
        shutil.copyfile(p, dest)
        return True

    def put_asset(self, tag, name, src):
        privacy_check.guard(src)  # inseparable: no upload without the privacy check
        d = self.root / "releases" / tag
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, d / (name + ".part"))
        (d / (name + ".part")).replace(d / name)

    def list_assets(self, tag):
        d = self.root / "releases" / tag
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def list_tags(self, prefix):
        d = self.root / "releases"
        return sorted(p.name for p in d.iterdir() if p.name.startswith(prefix)) if d.exists() else []

    def delete_release(self, tag):
        shutil.rmtree(self.root / "releases" / tag, ignore_errors=True)

    def get_control(self, name):
        p = self.root / "control" / name
        if not p.exists():
            return None, None
        b = p.read_bytes()
        return json.loads(b), hashlib.sha1(b).hexdigest()

    def put_control(self, name, obj, sha):
        p = self.root / "control" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() else None
        if cur != sha:
            raise Conflict(name)
        p.write_text(json.dumps(obj, indent=1), encoding="utf-8")


class Conflict(Exception):
    pass


class GitHubStore:
    """The private data repo: Release assets for big files, the "control" branch for small JSON (lock, heartbeat)."""
    API, UP = "https://api.github.com", "https://uploads.github.com"

    def __init__(self, repo, token):
        self.repo, self.token = repo, token

    def _req(self, method, url, body=None, data=None, ctype="application/json", accept="application/vnd.github+json"):
        if body is not None:
            data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "supermarket-prices-pipeline", **({"Content-Type": ctype} if data is not None else {})})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                if e.code in (404, 409, 422):
                    return e.code, e.read()
                if attempt == 3 or e.code < 500:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 3:
                    raise
            time.sleep(10 * (attempt + 1))

    def _release(self, tag, create=False):
        code, b = self._req("GET", f"{self.API}/repos/{self.repo}/releases/tags/{tag}")
        if code == 200:
            return json.loads(b)
        if not create:
            return None
        code, b = self._req("POST", f"{self.API}/repos/{self.repo}/releases",
                            {"tag_name": tag, "name": tag, "body": "Automatic: price data (see docs/OPERATIONS.md).",
                             "prerelease": tag == STATE_TAG})
        if code not in (200, 201):
            raise RuntimeError(f"cannot create release {tag}: {code} {b[:200]!r}")
        return json.loads(b)

    def get_asset(self, tag, name, dest):
        rel = self._release(tag)
        asset = next((a for a in (rel or {}).get("assets", []) if a["name"] == name), None)
        if not asset:
            return False
        code, b = self._req("GET", asset["url"], accept="application/octet-stream")
        if code != 200:
            raise RuntimeError(f"download {tag}/{name}: {code}")
        Path(dest).write_bytes(b)
        return True

    def put_asset(self, tag, name, src):
        privacy_check.guard(src)  # inseparable: no upload without the privacy check
        rel = self._release(tag, create=True)
        for a in rel.get("assets", []):
            if a["name"] in (name, name + ".new"):
                self._req("DELETE", a["url"])
        # upload as .new, then swap names: a failed upload never removes the last good file first
        url = rel["upload_url"].split("{")[0]
        code, b = self._req("POST", f"{url}?name={name}.new", data=Path(src).read_bytes(), ctype="application/octet-stream")
        if code not in (200, 201):
            raise RuntimeError(f"upload {tag}/{name}: {code} {b[:200]!r}")
        new = json.loads(b)
        for a in self._release(tag)["assets"]:
            if a["name"] == name:
                self._req("DELETE", a["url"])
        self._req("PATCH", new["url"], {"name": name})

    def list_assets(self, tag):
        return sorted(a["name"] for a in (self._release(tag) or {}).get("assets", []))

    def list_tags(self, prefix):
        tags = []
        for page in range(1, 11):
            code, b = self._req("GET", f"{self.API}/repos/{self.repo}/releases?per_page=100&page={page}")
            rels = json.loads(b) if code == 200 else []
            tags += [r["tag_name"] for r in rels if r["tag_name"].startswith(prefix)]
            if len(rels) < 100:
                break
        return sorted(tags)

    def delete_release(self, tag):
        rel = self._release(tag)
        if rel:
            self._req("DELETE", f"{self.API}/repos/{self.repo}/releases/{rel['id']}")
            self._req("DELETE", f"{self.API}/repos/{self.repo}/git/refs/tags/{tag}")

    def get_control(self, name):
        code, b = self._req("GET", f"{self.API}/repos/{self.repo}/contents/{name}?ref=control")
        if code != 200:
            return None, None
        j = json.loads(b)
        import base64
        return json.loads(base64.b64decode(j["content"])), j["sha"]

    def put_control(self, name, obj, sha):
        import base64
        body = {"message": f"{name}", "branch": "control",
                "content": base64.b64encode(json.dumps(obj, indent=1).encode()).decode(), **({"sha": sha} if sha else {})}
        code, b = self._req("PUT", f"{self.API}/repos/{self.repo}/contents/{name}", body)
        if code in (404, 409, 422):
            if b"branch" in b.lower() and b"not found" in b.lower() or b"No commit found" in b:
                self._make_control_branch()
                return self.put_control(name, obj, sha)
            raise Conflict(name)
        if code not in (200, 201):
            raise RuntimeError(f"control {name}: {code} {b[:200]!r}")

    def _make_control_branch(self):
        code, b = self._req("GET", f"{self.API}/repos/{self.repo}")
        default = json.loads(b)["default_branch"]
        code, b = self._req("GET", f"{self.API}/repos/{self.repo}/git/ref/heads/{default}")
        self._req("POST", f"{self.API}/repos/{self.repo}/git/refs", {"ref": "refs/heads/control", "sha": json.loads(b)["object"]["sha"]})


# ---------------- small helpers ----------------
def now():
    return datetime.now(timezone.utc)


class Log:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, *a):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] " + " ".join(str(x) for x in a)
        print(line, flush=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def run(cmd, env, log, timeout):
    log("$ " + " ".join(str(c) for c in cmd))
    p = subprocess.Popen([str(c) for c in cmd], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    t0 = time.time()
    for line in p.stdout:
        log("  " + line.rstrip())
        if time.time() - t0 > timeout:
            p.kill()
            raise RuntimeError(f"{cmd[2] if len(cmd) > 2 else cmd} took over {timeout} s")
    if p.wait() != 0:
        raise RuntimeError(f"{Path(str(cmd[2])).name} failed (exit {p.returncode})")


def tar_dir(folder, out, skip=()):
    with tarfile.open(out, "w:gz", compresslevel=6) as t:
        for p in sorted(Path(folder).rglob("*")):
            rel = p.relative_to(folder).as_posix()
            if p.is_file() and not any(rel == s or rel.startswith(s + "/") for s in skip):
                t.add(p, arcname=rel)


def untar(path, dest):
    dest = Path(dest).resolve()
    with tarfile.open(path) as t:
        for m in t.getmembers():  # never write outside dest
            if not (dest / m.name).resolve().is_relative_to(dest) or m.issym() or m.islnk():
                raise RuntimeError(f"unsafe path in {path}: {m.name}")
        t.extractall(dest, filter="data")


# ---------------- the lock and the heartbeat ----------------
def acquire(store, runner, run_id, log):
    cur, sha = store.get_control("lock.json")
    if cur and cur.get("holder") and cur["holder"] != run_id:
        age = (now() - datetime.fromisoformat(cur["since"])).total_seconds() / 3600
        if age < LOCK_STALE_H:
            log(f"another run holds the lock: {cur['runner']} since {cur['since']} - not running")
            return False
        log(f"stale lock from {cur['runner']} ({age:.1f} h) - taking over")
    try:
        store.put_control("lock.json", {"holder": run_id, "runner": runner, "since": now().isoformat(timespec="seconds")}, sha)
    except Conflict:
        log("lost the race for the lock - not running")
        return False
    return True


def release(store, run_id):
    cur, sha = store.get_control("lock.json")
    if cur and cur.get("holder") == run_id:
        store.put_control("lock.json", {"holder": None, "released": now().isoformat(timespec="seconds"),
                                        "runner": cur["runner"]}, sha)


# the chains publish the day's files around 05:00 Israel time: an unattended run that STARTED before this hour (UTC) has
# only part of them - it still builds and publishes, but it does not count as the day's run, so the later cron times
# still run. (02.12.2026: GitHub delivered a scheduled event at 00:12 UTC, ~13 h late; it counted as "done today" and the
# 06:10 / 08:54 runs skipped - the site kept 01.12 prices for half the chains.)
DAY_FILES_UTC_HOUR = 5


def heartbeat(store, runner, ok, data_date, extra=None, scheduled=False, full_day=True):
    """control/heartbeat.json. scheduled=True (an unattended Actions run: cron or the relay's trigger): the UTC day's
    result goes into scheduled_days {day: ok} (any success that day counts; last 14 days) - what the cutover counts.
    full_day=False (started before DAY_FILES_UTC_HOUR): not recorded in day_done, so backup times still run."""
    cur, sha = store.get_control("heartbeat.json")
    hb = dict(cur or {})
    hb[runner] = {"at": now().isoformat(timespec="seconds"), "ok": ok, "data_date": data_date, **(extra or {})}
    if ok:
        hb[f"{runner}_last_ok"] = hb[runner]["at"]
        hb["last_ok"] = {"runner": runner, "at": hb[runner]["at"], "data_date": data_date}
    if scheduled:
        days = dict(hb.get("scheduled_days") or {})
        day = now().strftime("%Y%m%d")
        days[day] = bool(days.get(day)) or ok
        hb["scheduled_days"] = dict(sorted(days.items())[-14:])
        if ok and full_day:
            done = dict(hb.get("day_done") or {})
            done[day] = True
            hb["day_done"] = dict(sorted(done.items())[-14:])
    store.put_control("heartbeat.json", hb, sha)


def unattended():
    """A run nobody started by hand: GitHub's cron, or the PC relay's trigger (GitHub's scheduler fired nothing for
    this repo on 01.12.2026, so the relay starts the pipeline right after its upload as a second, independent clock)."""
    return os.environ.get("GITHUB_EVENT_NAME") == "schedule" or os.environ.get("TRIGGER") == "relay"


def done_today(store):
    """True if an unattended run that started after the chains published (DAY_FILES_UTC_HOUR) already succeeded today
    (UTC) - backup cron times then skip. Manual runs and early (e.g. late-delivered overnight) runs don't count."""
    hb, _ = store.get_control("heartbeat.json")
    return bool(((hb or {}).get("day_done") or {}).get(now().strftime("%Y%m%d")))


def cutover_ready(hb, today):
    """The automatic cutover's rule: the two most recent days in scheduled_days are consecutive calendar days, both
    successful, and the newer one is today or yesterday (UTC)."""
    days = sorted((hb or {}).get("scheduled_days", {}).items())[-2:]
    if len(days) < 2 or not all(ok for _, ok in days):
        return False
    d1, d2 = (datetime.strptime(d, "%Y%m%d") for d, _ in days)
    t = datetime.strptime(today, "%Y%m%d")
    return (d2 - d1).days == 1 and (t - d2).days in (0, 1)


# ---------------- issues ----------------
class Issues:
    def __init__(self, repo, token, log, dry):
        self.repo, self.token, self.log, self.dry = repo, token, log, dry or not token

    def set(self, title, is_open, body=""):
        if self.dry:
            self.log(f"(issue {'OPEN' if is_open else 'close'}: {title})")
            return
        os.environ["GH_TOKEN"] = self.token
        try:
            gh_issue.main(["--repo", self.repo, "open" if is_open else "close", title, body])
        except Exception as e:  # noqa: BLE001 - an issue that can't be opened must not hide the run's own result
            self.log(f"issue '{title}' could not be updated: {e}")


# ---------------- the run ----------------
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runner", choices=["vm", "actions", "pc"], required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--store-dir", help="a local folder instead of the private repo")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--from-cache", metavar="DAY")
    ap.add_argument("--skip-if-done", action="store_true", help="exit if a scheduled run already succeeded today (backup cron times)")
    a = ap.parse_args(argv)

    work = Path(a.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    log = Log(work / f"run-{stamp}-{a.runner}.log")
    token = os.environ.get("VM_DATA_TOKEN") or os.environ.get("DATA_TOKEN") or ""
    repo = os.environ.get("DATA_REPO", "SegevDataScience/supermarket-prices-data")
    store = LocalStore(a.store_dir) if a.store_dir else GitHubStore(repo, token)
    if not a.store_dir and not token:
        sys.exit("no token: set VM_DATA_TOKEN (VM) / DATA_TOKEN (Actions), or use --store-dir")
    issues = Issues(repo, token, log, dry=bool(a.store_dir))
    run_id = f"{a.runner}-{os.getpid()}-{int(time.time())}"
    tag = {"vm": "VM", "actions": "Actions", "pc": "PC"}[a.runner]

    if a.skip_if_done and done_today(store):
        log("a scheduled run already succeeded today - nothing to do (backup cron time)")
        return 0
    if not acquire(store, a.runner, run_id, log):
        return 0
    t0, ok, data_date, problems = time.time(), False, None, []
    full_day = now().hour >= DAY_FILES_UTC_HOUR
    try:
        data_date = steps(a, work, store, log, issues, problems)
        ok = True
    except Exception as e:  # noqa: BLE001
        log("FAILED: " + "".join(traceback.format_exception_only(type(e), e)).strip())
        log(traceback.format_exc())
        problems.append(str(e))
    finally:
        took = round(time.time() - t0)
        log(f"run {'OK' if ok else 'FAILED'} in {took} s")
        try:
            store.put_asset(f"logs-{stamp[:6]}", log.path.name, log.path)
        except Exception as e:  # noqa: BLE001
            log(f"log upload failed: {e}")
        issues.set(f"Daily run failed ({tag})", not ok,
                   f"{now().isoformat(timespec='minutes')}: {'; '.join(problems)[:1500]}\nLog: release logs-{stamp[:6]}, "
                   f"{log.path.name}. The site keeps its last good data." if not ok else f"Recovered: run OK at {now().isoformat(timespec='minutes')}.")
        try:
            heartbeat(store, a.runner, ok, data_date, {"seconds": took}, scheduled=unattended(), full_day=full_day)
            if not a.store_dir:
                daily_status(store, repo, token, a, ok, took, problems, log)
        except Exception as e:  # noqa: BLE001 - status reporting must not hide the run's result
            log(f"daily status not updated: {e}")
        finally:
            release(store, run_id)
    return 0 if ok else 1


def steps(a, work, store, log, issues, problems):
    cache, wdir, dl = work / "cache", work / "work", work / "dl"
    for d in (cache, wdir, dl):
        d.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "IL_SUPERMARKETS_CACHE": str(cache), "IL_SUPERMARKET_WORK_DIR": str(wdir), "IL_RUNNER": a.runner,
           "IL_SUPERMARKET_PLUGIN_DIR": str(ROOT / "vendor" / "il-supermarket-compare"), "PYTHONIOENCODING": "utf-8"}
    if a.runner == "actions":
        env["IL_SKIP_CHAINS"] = ",".join(ISRAEL_ONLY)

    # 2. restore
    log("== restore")
    if store.get_asset(STATE_TAG, "state.tar.gz", dl / "state.tar.gz"):
        untar(dl / "state.tar.gz", work / "state")
        for f in (work / "state" / "work").glob("*"):
            shutil.copyfile(f, wdir / f.name)
        for f in (work / "state" / "cache").glob("*"):
            shutil.copyfile(f, cache / f.name)
        log(f"state: {len(list((work / 'state').rglob('*.json')))} files")
    else:
        log("state: none yet (first run)")
    # the Carrefour branch-ID table: on the control branch, so it can be reviewed / edited in the GitHub web editor
    car, car_sha = store.get_control("carrefour_ids.json")
    if car is None:
        car = json.loads((ROOT / "ops" / "carrefour_ids.seed.json").read_text(encoding="utf-8"))
        log("carrefour_ids: none in the data repo yet - starting from ops/carrefour_ids.seed.json")
    (wdir / "carrefour_ids.json").write_text(json.dumps(car, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    for f in (ROOT / "family" / "data").glob("*.json"):  # product decisions (public, in the repo)
        shutil.copyfile(f, wdir / f.name)
    prev_snap, registry = dl / "snapshot.parquet", dl / "registry.parquet"
    if store.get_asset(STATE_TAG, "snapshot.parquet", prev_snap) and             store.get_asset(STATE_TAG, "snapshot.items.parquet", H.items_path(prev_snap)):
        log(f"snapshot: {H.to_cache(prev_snap, cache)} branches restored as fallback files")
    else:
        prev_snap = None
        log("snapshot: none yet")
    if not store.get_asset(STATE_TAG, "registry.parquet", registry):
        registry = None
    site = ROOT / "site"
    if store.get_asset(STATE_TAG, "site.tar.gz", dl / "site.tar.gz"):
        shutil.rmtree(site, ignore_errors=True)
        untar(dl / "site.tar.gz", site)
        log("live site restored")

    # the Israel-only chains: Kaggle mirror (gated) -> PC relay -> last good (ops/sources.py)
    src_report = None
    if a.runner in ("actions", "vm") and not a.from_cache:
        import sources
        src_report = sources.merge(cache, wdir, datetime.now().strftime("%Y%m%d"), store, log, issues)

    # 3. build, 4. page
    log("== build")
    build = [sys.executable, "-B", "family/build_regions.py"] + (["--from-cache", a.from_cache] if a.from_cache else [])
    run(build, env, log, timeout=3 * 3600)
    run([sys.executable, "-B", "family/daily_page.py", "--publish"], env, log, timeout=1800)
    # SEC10/11: poisoned names must render as plain text, and the page must work under its Content-Security-Policy
    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    if chrome and shutil.which("node"):
        log("== XSS / CSP check")
        run(["node", "ops/xss_check.mjs", str(site)], {**env, "CHROME": chrome}, log, timeout=600)
    elif os.environ.get("GITHUB_ACTIONS"):
        raise RuntimeError("XSS / CSP check could not run (no browser or node on the runner)")
    health = json.loads((site / "data" / "health.json").read_text(encoding="utf-8"))
    if src_report is not None:  # which source each Israel-only chain came from today, the Kaggle gate
        health["sources"] = src_report
        (site / "data" / "health.json").write_text(json.dumps(health, ensure_ascii=False, indent=1), encoding="utf-8")
    data_date = health.get("data_date")

    # 5. privacy
    log("== privacy check")
    bad = privacy_check.scan(site)
    if bad:
        raise RuntimeError("privacy check failed: " + "; ".join(bad[:10]))

    # 6. history
    log("== history")
    day = a.from_cache or datetime.now().strftime("%Y%m%d")
    stores = json.loads((site / "data" / "stores.json").read_text(encoding="utf-8"))["stores"]
    snap = dl / f"snapshot-{day}.parquet"
    sn = H.snapshot(cache, [s["ref"] for s in stores], day, snap, registry=registry)
    size = lambda p: f"{(p.stat().st_size + H.items_path(p).stat().st_size) / 1e6:.1f} MB"  # noqa: E731
    log(f"snapshot {day}: {sn['branches']} branches, {sn['rows']} rows, {sn['new_vars']} new variants, {size(snap)}")
    reg_out = dl / "registry-new.parquet"
    H.save_registry(sn["registry"], reg_out)

    def put(tag, name, path):  # a file and its items (dimension) file
        store.put_asset(tag, name, path)
        store.put_asset(tag, name.replace(".parquet", ".items.parquet"), H.items_path(path))
    month = f"history-{day[:4]}-{day[4:6]}"
    try:
        have = store.list_assets(month)
        # monthly full on the month's first run (or with no previous snapshot); a rerun on the full's own day
        # replaces the full - a delta dated the same day as the full would be skipped by a restore
        if not any(n.startswith("full-") for n in have) or prev_snap is None or f"full-{day}.parquet" in have:
            put(month, f"full-{day}.parquet", snap)
            log(f"{month}: full-{day}.parquet (monthly full) {size(snap)}")
        else:
            d = dl / f"delta-{day}.parquet"
            st = H.delta(prev_snap, snap, d, sn["registry"].new)
            put(month, d.name, d)
            log(f"{month}: {d.name} {st} {size(d)}")
        put(STATE_TAG, "snapshot.parquet", snap)
        store.put_asset(STATE_TAG, "registry.parquet", reg_out)
        cleaned = relay_cleanup(store, day, log)
        if cleaned:
            health["relay_cleanup"] = cleaned
            (site / "data" / "health.json").write_text(json.dumps(health, ensure_ascii=False, indent=1), encoding="utf-8")
        issues.set("Backup failed", False, "History upload OK again.")
    except Exception as e:  # noqa: BLE001 - the site still publishes; the issue says the backup is behind
        problems.append(f"backup: {e}")
        log(f"backup FAILED: {e}")
        issues.set("Backup failed", True, f"History upload for {day} failed: {e}")

    # 7. publish
    if a.no_publish:
        log("== publish skipped (--no-publish)")
    else:
        log("== publish")
        tar_dir(site, dl / "site.tar.gz", skip=("data.build", "data.old"))
        store.put_asset(STATE_TAG, "site.tar.gz", dl / "site.tar.gz")
        log(f"site bundle {(dl / 'site.tar.gz').stat().st_size / 1e6:.1f} MB uploaded")
        deploy(a.runner, log)

    # 8. save state, issues from health.json
    st = work / "state-out"
    for sub in ("work", "cache"):
        (st / sub).mkdir(parents=True, exist_ok=True)
    for n in WORK_STATE:
        if (wdir / n).exists():
            shutil.copyfile(wdir / n, st / "work" / n)
    week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y%m%d")
    for g in CACHE_STATE_GLOBS:
        for f in cache.glob(g):
            if f.name.startswith("stores-") and f.stem.rsplit("-", 1)[-1] < week_ago:
                continue
            shutil.copyfile(f, st / "cache" / f.name)
    car_new = json.loads((wdir / "carrefour_ids.json").read_text(encoding="utf-8"))
    if car_new != car:
        try:
            store.put_control("carrefour_ids.json", car_new, car_sha)
            log("carrefour_ids: new mappings saved (status new)")
        except Conflict:  # edited on GitHub meanwhile: keep the edit; the new mapping comes back tomorrow
            log("carrefour_ids: changed in the data repo during the run - not overwritten")
    tar_dir(st, dl / "state.tar.gz")
    store.put_asset(STATE_TAG, "state.tar.gz", dl / "state.tar.gz")
    log("state saved")
    np_ = not_publishing_changes(store, health.get("not_publishing", []), issues)
    health_issues(health, wdir, issues, np_)
    return data_date


def relay_cleanup(store, today, log, keep_days=3):
    """Delete relay-YYYY-MM-DD releases older than keep_days, ONLY when the history already holds that day (its
    full-/delta-<day> file exists in history-YYYY-MM) - an unconsumed bundle is never deleted. Returns the log."""
    limit = (datetime.strptime(today, "%Y%m%d") - timedelta(days=keep_days)).strftime("%Y%m%d")
    done, months = [], {}
    for tag in store.list_tags("relay-"):
        d = tag[6:].replace("-", "")
        if len(d) != 8 or d >= limit:
            continue
        m = f"history-{d[:4]}-{d[4:6]}"
        months.setdefault(m, store.list_assets(m))
        if any(n in (f"full-{d}.parquet", f"delta-{d}.parquet") for n in months[m]):
            store.delete_release(tag)
            done.append({"release": tag, "deleted": now().isoformat(timespec="seconds"), "history": m})
            log(f"relay cleanup: deleted {tag} (in {m})")
        else:
            log(f"relay cleanup: kept {tag} - not in the history yet")
    return done


def daily_status(store, repo, token, a, ok, took, problems, log):
    """One issue "Daily status" in the private repo, its body replaced after every run (GitHub e-mails the update)."""
    site = ROOT / "site" / "data" / "health.json"
    h = json.loads(site.read_text(encoding="utf-8")) if site.exists() else {}
    rhb, _ = store.get_control("relay-heartbeat.json")
    run = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    used = (h.get("sources") or {}).get("used", {})
    nl = "\n"
    rows = nl.join(f"| {c.get('name', k)} | {c.get('stores')}/{c.get('expected')} | {used.get(k, 'direct')} | {c.get('newest')} |"
                   for k, c in sorted((h.get("chains") or {}).items()))
    kg = (h.get("sources") or {}).get("kaggle", {})
    relay = {k: (rhb or {}).get(k) for k in ("at", "ok", "day", "release", "pc_cutover", "mode", "peak_mb", "run_s",
                                             "last_skip", "last_error")}
    relay_chains = {k: {x: v.get(x) for x in ("ok", "expected", "newest")} for k, v in ((rhb or {}).get("chains") or {}).items()}
    parts = [
        f"**{'OK' if ok else 'FAILED'}** - {datetime.now().strftime('%d.%m.%Y %H:%M')} ({a.runner}, {took} s) - [run]({run})",
        f"Data date: {h.get('data_date')} - branches {h.get('branches')} - products {h.get('products')}",
        "| chain | branches | source | newest |" + nl + "|---|---|---|---|" + nl + rows,
        f"Relay release used: {(h.get('sources') or {}).get('relay', {}).get('release')} - "
        + (f"Kaggle: {kg['skipped']}" if kg.get("skipped") else
           f"Kaggle gate: {kg.get('gate')} (match {kg.get('cross_check_rate')}, {kg.get('cross_check_pairs')} pairs, "
           f"version age {kg.get('age_h')} h){' - ' + kg['error'] if kg.get('error') else ''} - completeness: "
           + json.dumps({c: {"gate": (kg[c].get("completeness") or {}).get("gate"), "min": (kg[c].get("completeness") or {}).get("min"),
                             "lost_rows": (kg[c].get("dropped_rows") or {}).get("kaggle_non_numeric_price", 0)}
                         for c in ("carrefour", "victory", "hazihinam") if isinstance(kg.get(c), dict)})),
        "Relay heartbeat: " + json.dumps(relay, ensure_ascii=False) + nl + "Relay chains: " + json.dumps(relay_chains, ensure_ascii=False),
        f"Failed controls: {[c['id'] for c in h.get('controls', []) if not c.get('ok')]}" + nl
        + f"Relay cleanup: {h.get('relay_cleanup', [])}",
    ]
    if problems:
        parts.append("Problems: " + "; ".join(problems)[:1500])
    try:  # the acceptance table; opens "Project complete" once when every row passes (ops/acceptance.py)
        import acceptance
        parts.append("Acceptance:" + nl + acceptance.report(store, repo, token, os.environ.get("SITE_REPO"),
                                                            os.environ.get("GITHUB_TOKEN"), h, log))
    except Exception as e:  # noqa: BLE001 - the table must not stop the status update
        parts.append(f"Acceptance: not checked ({type(e).__name__}: {e})"[:300])
    body = (nl + nl).join(parts)
    os.environ["GH_TOKEN"] = token
    issue = gh_issue.find_open(repo, "Daily status")
    if issue:
        gh_issue.call("PATCH", f"/repos/{repo}/issues/{issue['number']}", {"body": body})
        gh_issue.call("POST", f"/repos/{repo}/issues/{issue['number']}/comments", {"body": f"Updated: {'OK' if ok else 'FAILED'} ({run})"})
    else:
        gh_issue.call("POST", f"/repos/{repo}/issues", {"title": "Daily status", "body": body, "labels": [gh_issue.LABEL]})
    log("daily status updated")


def deploy(runner, log):
    """Start the Pages deploy workflow in the public repo (it takes site.tar.gz from the private repo)."""
    tok = os.environ.get("VM_DEPLOY_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not tok:
        log("deploy: no token - skipped (PC/local run)")
        return
    repo = os.environ.get("SITE_REPO", "SegevDataScience/supermarket-prices")
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/family-page.yml/dispatches",
                                 data=json.dumps({"ref": "main", "inputs": {"source": runner}}).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
                                          "User-Agent": "supermarket-prices-pipeline"})
    with urllib.request.urlopen(req, timeout=60) as r:
        log(f"deploy workflow started ({r.status})")


def not_publishing_changes(store, now_np, issues):
    """Any chain with no valid file for any branch in our areas for > 7 days is "not publishing" (excluded; the site
    says "אין נתונים עדכניים – הרשת לא מפרסמת כרגע"). Its stale-data issue is closed with a one-time explanation, and a
    one-time notice is sent when it publishes again - no issue stays open for a chain that simply stopped."""
    prev, sha = store.get_control("not_publishing.json")
    prev = set((prev or {}).get("chains", []))
    now_np = set(now_np)
    for c in sorted(now_np - prev):
        issues.set(f"Stale data: {c}", False, f"{c} has had no valid file for any branch in our areas for over 7 days: it is now "
                   "listed as not publishing (excluded, with a notice on the site) and returns automatically when it publishes again.")
    for c in sorted(prev - now_np):
        issues.set(f"Chain publishing again: {c}", True, f"{c} publishes again and is back in the comparison.")
        issues.set(f"Chain publishing again: {c}", False, "One-time notice.")
    if now_np != prev:
        store.put_control("not_publishing.json", {"chains": sorted(now_np), "at": now().isoformat(timespec="seconds")}, sha)
    return now_np


def health_issues(health, wdir, issues, not_publishing=()):
    for key, c in sorted(health.get("chains", {}).items()):
        name = key
        exp = c.get("expected") or 0
        if key in not_publishing:
            continue  # handled by not_publishing_changes (no open-ended stale issue)
        issues.set(f"Stale data: {name}", bool(c.get("stale")),
                   f"{name}: newest file {c.get('newest')}, more than 3 days old." if c.get("stale") else "Fresh data again.")
        share = (c.get("rejected") or 0) / exp if exp else 0
        issues.set(f"Files rejected: {name}", share > 0.20,
                   f"{name}: {c.get('rejected')} of {exp} files rejected ({share:.0%}). Reasons: {c.get('reasons')}"
                   if share > 0.20 else "Back under 20%.")
    car = health.get("carrefour_ids", {})
    new = car.get("new_to_review") or {}
    issues.set("Carrefour: new branch-ID mappings to review", bool(new),
               "New Carrefour branch -> inner id mappings (accepted by the name rule, please review; set status to "
               "\"reviewed\" in carrefour_ids.json in the data repo state, or move to \"blocked\"):\n"
               + "\n".join(f"- {k} -> {v['inner']}: {v.get('evidence')}" for k, v in new.items()) if new else "Reviewed.")
    rej = car.get("rejected") or []
    issues.set("Carrefour: copied or doubled price files", bool(rej),
               f"Rejected today: branches {rej}. Same file for two branches: {car.get('same_file')}. Pairs compared: "
               + "; ".join(f"{p['branches']} {p['similarity']:.0%} {p['verdict']}" for p in car.get("shared_inner_pairs", []))
               if rej else "None today.")
    cp = health.get("controlled_prices", {})
    issues.set("Controlled prices: source unreachable", bool(cp.get("source_problem")),
               f"Using the last good list from {cp.get('fetched_at')}: {cp.get('source_problem')}" if cp.get("source_problem")
               else "The official list is reachable again.")


if __name__ == "__main__":
    sys.exit(main())
