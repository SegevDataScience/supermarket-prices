"""The project's acceptance table, checked after every daily run (GOAL B8).

    table = evaluate(facts)        -> [(id, item, ok, evidence)]   pure: facts in, verdicts out (tests/test_ops.py)
    facts = gather(store, ...)     -> what evaluate needs, read from the private repo, the public repo and health.json
    report(...)                    -> the table goes into "Daily status"; when every row passes the first time, the
                                      issue "Project complete" is opened once with the table + docs/OPERATIONS.md.
"""
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRESH_H = 36
REVIEW_ONLY = {"Daily status", "Project complete", "Carrefour: new branch-ID mappings to review"}


def _age_h(iso, now):
    try:
        return (now - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() / 3600
    except (AttributeError, ValueError):
        return None


def evaluate(f):
    """facts -> rows (id, item, ok, evidence). Missing facts fail (never pass by default)."""
    now = f.get("now") or datetime.now(timezone.utc)
    hb, rhb, flags, clog, health = (f.get(k) or {} for k in ("heartbeat", "relay_heartbeat", "flags", "cleanup_log", "health"))
    rows = []

    def row(i, item, ok, ev):
        rows.append((i, item, bool(ok), ev))
    last = hb.get("last_ok") or {}
    a = _age_h(last.get("at"), now)
    row("A1", "Daily Actions run publishes the site", last.get("runner") == "actions" and a is not None and a <= FRESH_H,
        f"last ok: {last.get('runner')} {last.get('at')}")
    row("A3", "Privacy CI (planted file caught) passes on main", f.get("privacy_ci") == "success", f"last run: {f.get('privacy_ci')}")
    days = hb.get("scheduled_days") or {}
    row("B5", "Cutover done (2 scheduled days OK, pages branch deleted)",
        flags.get("cutover") == "done" and f.get("pages_branch") == "absent", f"cutover={flags.get('cutover')}, pages branch {f.get('pages_branch')}, scheduled days {days}")
    after = clog.get("after")
    row("B6", "PC side done: old task off, local price data deleted (logged)",
        flags.get("pc_cleanup") == "done" and flags.get("old_task_disabled") is True and after == [],
        f"pc_cleanup={flags.get('pc_cleanup')}, old task disabled={flags.get('old_task_disabled')}, deleted {len(clog.get('deleted') or [])} paths, left {after}")
    gate = f.get("site_gate") or {}
    failing = [r["id"] for r in ((gate.get("targets") or {}).get("rows") or []) if not r.get("ok")]
    row("B7", "site-v2 merged after its QA + speed checks passed", f.get("site_v2") == "merged",
        f"site-v2: {f.get('site_v2')}; last gate {gate.get('at')}: {gate.get('state')}/{gate.get('job')}, failing {failing}")
    ra = _age_h(rhb.get("at"), now)
    row("B9", "PC relay heartbeat fresh and OK", rhb.get("ok") is True and ra is not None and ra <= FRESH_H, f"relay at {rhb.get('at')}, ok={rhb.get('ok')}")
    dd = str(health.get("data_date") or "")
    row("H1", "Today's history backup in the private repo", bool(dd) and f.get("history_for") == dd, f"data date {dd}, backup {f.get('history_for')}")
    stale = [k for k, c in (health.get("chains") or {}).items()
             if c.get("stores") == 0 and k not in (health.get("not_publishing") or {})]
    row("H2", "Every chain has data or a 'not publishing' notice", "chains" in health and not stale, f"without data or notice: {stale}")
    bad = [t for t in (f.get("open_issues") or []) if t not in REVIEW_ONLY]
    row("H3", "No open failure issues", f.get("open_issues") is not None and not bad, f"open: {bad}")
    sec = (f.get("security") or {}).get("items") or {}
    for i, item in SEC_ITEMS:
        r = sec.get(i) or {}
        row(i, item, r.get("ok") is True, f"{r.get('evidence', 'not audited yet (python ops/security_audit.py)')} "
            f"[audit {(f.get('security') or {}).get('at', '-')}]")
    return rows


SEC_ITEMS = [("SEC1", "main protected: no force-push/deletion, checks tests + privacy required"),
             ("SEC2", "secret scanning + push protection"), ("SEC3", "Dependabot alerts + version-update PRs (never auto-merged)"),
             ("SEC4", "Actions: fork runs need approval, token read-only by default, no pull_request_target"),
             ("SEC5", "nobody but the owner: collaborators, keys, webhooks"),
             ("SEC6", "workflows: minimal permissions, SHA-pinned actions, no untrusted input in run:"),
             ("SEC7", "public logs audited, leaks removed"), ("SEC8", "secrets inventoried, unused revoked, yearly rotation"),
             ("SEC9", "weekly secret scan of both repos + the site"), ("SEC10", "untrusted names shown as text (browser-tested)"),
             ("SEC11", "Content-Security-Policy, no third-party scripts, no secrets in the bundle"),
             ("SEC12", "no token stored on the PC (files, env, scheduled tasks)")]


def table_md(rows):
    return "| id | item | result | evidence |\n|---|---|---|---|\n" + "\n".join(
        f"| {i} | {item} | {'PASS' if ok else 'not yet'} | {ev[:200]} |" for i, item, ok, ev in rows)


def _gh(path, token):
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "User-Agent": "acceptance"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None


def gather(store, data_repo, data_token, site_repo, site_token, health):
    f = {"health": health, "now": datetime.now(timezone.utc)}
    for key, name in (("heartbeat", "heartbeat.json"), ("relay_heartbeat", "relay-heartbeat.json"),
                      ("flags", "flags.json"), ("cleanup_log", "cleanup-log.json"), ("site_gate", "site-v2-gate.json"),
                      ("security", "security.json")):
        f[key] = store.get_control(name)[0]
    dd = str(health.get("data_date") or "")
    if dd:
        names = store.list_assets(f"history-{dd[:4]}-{dd[4:6]}")
        f["history_for"] = dd if (f"full-{dd}.parquet" in names or f"delta-{dd}.parquet" in names) else None
    if site_repo and site_token:
        _, runs = _gh(f"/repos/{site_repo}/actions/workflows/privacy-ci.yml/runs?branch=main&status=completed&per_page=1", site_token)
        f["privacy_ci"] = ((runs or {}).get("workflow_runs") or [{}])[0].get("conclusion")
        code, _ = _gh(f"/repos/{site_repo}/git/ref/heads/pages", site_token)
        f["pages_branch"] = "absent" if code == 404 else "present" if code == 200 else f"unknown ({code})"
        code, cmp_ = _gh(f"/repos/{site_repo}/compare/main...site-v2", site_token)
        f["site_v2"] = ("merged" if code == 200 and cmp_.get("ahead_by") == 0 else
                        "merged" if code == 404 and (f.get("flags") or {}).get("site_v2") == "merged" else
                        f"not merged ({cmp_.get('ahead_by')} commits ahead)" if code == 200 else f"unknown ({code})")
    code, issues = _gh(f"/repos/{data_repo}/issues?state=open&per_page=100", data_token)
    f["open_issues"] = [i["title"] for i in issues if "pull_request" not in i] if code == 200 else None
    return f


def report(store, data_repo, data_token, site_repo, site_token, health, log):
    """-> markdown table for "Daily status". Opens "Project complete" once, the first time every row passes."""
    rows = evaluate(gather(store, data_repo, data_token, site_repo, site_token, health))
    md = table_md(rows)
    if all(ok for _, _, ok, _ in rows):
        code, found = _gh(f"/repos/{data_repo}/issues?state=all&labels=auto&per_page=100", data_token)
        if code == 200 and not any(i["title"] == "Project complete" for i in found):
            import gh_issue
            os.environ["GH_TOKEN"] = data_token
            ops = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            body = (f"Every acceptance item passed on {datetime.now(timezone.utc):%d.%m.%Y %H:%M} UTC - the project runs "
                    f"autonomously.\n\n{md}\n\n---\n\n# docs/OPERATIONS.md\n\n{ops}")[:65000]
            gh_issue.call("POST", f"/repos/{data_repo}/issues", {"title": "Project complete", "body": body, "labels": [gh_issue.LABEL]})
            log("acceptance: all PASS - issue 'Project complete' opened")
    log(f"acceptance: {sum(ok for _, _, ok, _ in rows)}/{len(rows)} pass")
    return md
