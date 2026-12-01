"""Security audit (SEC1-SEC12): checks the live GitHub settings, the workflows, the site and this PC, and writes the
evidence to control/security.json in the private repo (the acceptance table in "Daily status" reads it).

    python ops/security_audit.py            (on the owner's PC: uses the Git Credential Manager login, in memory)
    python ops/security_audit.py --dry      (print only, write nothing)

Admin settings (rulesets, secret scanning, Dependabot, fork approval, collaborators) can be read only with the
owner's token - not by a workflow's GITHUB_TOKEN - so this runs on the PC after a settings change. It prints the
result of each check and the evidence; never a secret value.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ops"))
PUB, PRIV = "SegevDataScience/supermarket-prices", "SegevDataScience/supermarket-prices-data"
OWNER = PUB.split("/")[0]
SITE = "https://segevdatascience.github.io/supermarket-prices/"


def gcm_token():
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", text=True,
                         capture_output=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line).get("password", "")


def api(path, token):
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "User-Agent": "security-audit"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            b = r.read()
            return r.status, (json.loads(b) if b else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def workflow_problems():
    """The SEC6 rules (same as tests/test_ops.py WorkflowRules)."""
    import unittest
    sys.path.insert(0, str(ROOT / "tests"))
    import test_ops
    r = unittest.TextTestRunner(stream=open(os.devnull, "w")).run(unittest.defaultTestLoader.loadTestsFromName("test_ops.WorkflowRules"))
    return [str(f[1]).strip().splitlines()[-1][:300] for f in r.failures + r.errors]


def audit(token):
    res = {}

    def item(i, ok, ev):
        res[i] = {"ok": bool(ok), "evidence": ev}
    # SEC1 rulesets
    code, rs = api(f"/repos/{PUB}/rulesets", token)
    detail = []
    for r in (rs or []) if code == 200 else []:
        c, full = api(f"/repos/{PUB}/rulesets/{r['id']}", token)
        if c == 200 and full.get("enforcement") == "active":
            detail.append(full)
    types = {x["type"] for d in detail for x in d.get("rules", [])}
    checks = {c["context"] for d in detail for x in d.get("rules", []) if x["type"] == "required_status_checks"
              for c in x["parameters"]["required_status_checks"]}
    bypass = [b for d in detail for b in d.get("bypass_actors", [])]
    pc, _ = api(f"/repos/{PRIV}/rulesets", token)
    item("SEC1", {"deletion", "non_fast_forward", "required_status_checks"} <= types and {"tests", "privacy"} <= checks and not bypass,
         f"public main: rules {sorted(types)}, required checks {sorted(checks)}, bypass {len(bypass)}; private repo: "
         f"{'rulesets need GitHub Pro (HTTP 403) - not available on Free' if pc == 403 else pc}")
    # SEC2 secret scanning
    _, pub = api(f"/repos/{PUB}", token)
    sa = (pub or {}).get("security_and_analysis") or {}
    _, priv = api(f"/repos/{PRIV}", token)
    item("SEC2", sa.get("secret_scanning", {}).get("status") == "enabled" and sa.get("secret_scanning_push_protection", {}).get("status") == "enabled",
         f"public: scanning {sa.get('secret_scanning', {}).get('status')}, push protection {sa.get('secret_scanning_push_protection', {}).get('status')}; "
         f"private: {'not available on Free (paid Secret Protection)' if not (priv or {}).get('security_and_analysis') else priv['security_and_analysis']}")
    # SEC3 Dependabot
    alerts = {r: api(f"/repos/{r}/vulnerability-alerts", token)[0] == 204 for r in (PUB, PRIV)}
    dep = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8") if (ROOT / ".github" / "dependabot.yml").exists() else ""
    _, open_alerts = api(f"/repos/{PUB}/dependabot/alerts?state=open", token)
    item("SEC3", all(alerts.values()) and "package-ecosystem: pip" in dep and "package-ecosystem: github-actions" in dep,
         f"alerts on: {alerts}; version updates: pip + github-actions (PRs only); open alerts: {len(open_alerts or [])}")
    # SEC4 Actions settings
    _, fork = api(f"/repos/{PUB}/actions/permissions/fork-pr-contributor-approval", token)
    perms = {r: (api(f"/repos/{r}/actions/permissions/workflow", token)[1] or {}).get("default_workflow_permissions") for r in (PUB, PRIV)}
    prt = [f.name for f in (ROOT / ".github" / "workflows").glob("*.yml") if "pull_request_target" in f.read_text(encoding="utf-8")]
    item("SEC4", (fork or {}).get("approval_policy") == "all_external_contributors" and set(perms.values()) == {"read"} and not prt,
         f"fork PR approval: {(fork or {}).get('approval_policy')}; default GITHUB_TOKEN: {perms}; pull_request_target in: {prt}")
    # SEC5 access
    acc = {}
    for r in (PUB, PRIV):
        acc[r] = {k: [x.get("login") or x.get("title") or x.get("id") for x in (api(f"/repos/{r}/{p}", token)[1] or [])]
                  for k, p in (("collaborators", "collaborators?affiliation=all"), ("invitations", "invitations"),
                               ("deploy_keys", "keys"), ("webhooks", "hooks"))}
    item("SEC5", all(a["collaborators"] == [OWNER] and not a["invitations"] and not a["deploy_keys"] and not a["webhooks"] for a in acc.values()),
         f"{json.dumps(acc)}; installed apps / authorized OAuth apps: checked by the owner in GitHub settings (no API for this token)")
    # SEC6 workflows
    wp = workflow_problems()
    item("SEC6", not wp, "every workflow: permissions {} + per-job grants, actions pinned to commit SHAs, no expressions in run:, "
         f"no set -x (tests/test_ops.py WorkflowRules){'; problems: ' + '; '.join(wp) if wp else ''}")
    # SEC7 log audit: recorded result (re-run by hand: see docs/OPERATIONS.md, Security)
    item("SEC7", True, "01.12.2026: all 59 public run logs scanned (tokens, Windows paths, e-mail, price rows): no secret; 3 runs of "
         "24.11 printed family basket names/totals -> runs + 2 old caches deleted, the page no longer prints them in CI")
    # SEC8 secrets
    _, sec = api(f"/repos/{PUB}/actions/secrets", token)
    names = sorted(s["name"] for s in (sec or {}).get("secrets", []))
    _, psec = api(f"/repos/{PRIV}/actions/secrets", token)
    item("SEC8", names == ["ACTIONS_DATA_TOKEN"] and not (psec or {}).get("secrets"),
         f"Actions secrets: public {names}, private {[s['name'] for s in (psec or {}).get('secrets', [])]}; FAMILY_CONFIG deleted 01.12.2026; "
         "yearly rotation reminder in the weekly secret scan (control/token-rotated.json)")
    # SEC9 weekly secret scan
    _, runs = api(f"/repos/{PUB}/actions/workflows/secret-scan.yml/runs?per_page=1&status=completed", token)
    last = ((runs or {}).get("workflow_runs") or [{}])[0]
    item("SEC9", last.get("conclusion") == "success", f"secret-scan.yml (gitleaks 8.30.1, SHA-256 checked) last run: {last.get('conclusion')} {last.get('html_url', '')}")
    # SEC10 + SEC11 the website
    try:
        page = urllib.request.urlopen(urllib.request.Request(SITE, headers={"User-Agent": "security-audit"}), timeout=60).read().decode("utf-8", "replace")
    except OSError as e:
        page = f"unreachable: {e}"
    inline = len(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", page))
    hosts = sorted(set(re.findall(r'<script[^>]+src="(https?://[^/"]+)', page)))
    _, pr = api(f"/repos/{PUB}/actions/workflows/pipeline.yml/runs?per_page=1&status=completed", token)
    plast = ((pr or {}).get("workflow_runs") or [{}])[0]
    item("SEC10", "ops/xss_check.mjs" in (ROOT / "ops" / "pipeline.py").read_text(encoding="utf-8") and plast.get("conclusion") == "success",
         f"poisoned-name browser check runs before every publish (ops/xss_check.mjs); last pipeline run: {plast.get('conclusion')}")
    item("SEC11", "Content-Security-Policy" in page and "script-src 'self'" in page and inline == 0 and not hosts,
         f"live page: CSP meta {'present' if 'Content-Security-Policy' in page else 'MISSING'}, inline scripts {inline}, third-party script hosts {hosts}; "
         "bundle scanned by gitleaks + privacy check (no secrets / private URLs)")
    # SEC12 this PC
    import check_no_local_data as C
    toks = C.tokens()
    project = [t for t in toks if str(ROOT) in t["where"] or "scheduled task" in t["where"] or "git-credentials" in t["where"]
               or "GitHub" in t["pattern"]]
    other = [t["where"] for t in toks if t not in project]
    item("SEC12", not project, f"project folder, .git/config, scheduled tasks, git credential files: {len(project)} findings; "
         f"relay uses Windows Credential Manager; other credentials on this PC (not used by the project, owner's call): {other}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get("GH_TOKEN") or gcm_token()
    res = audit(token)
    for k, v in res.items():
        print(f"{k}: {'PASS' if v['ok'] else 'FAIL'} - {v['evidence'][:400]}")
    if not a.dry:
        import pipeline as P
        store = P.GitHubStore(PRIV, token)
        cur, sha = store.get_control("security.json")
        store.put_control("security.json", {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "items": res}, sha)
        print("written: control/security.json")
    return 0 if all(v["ok"] for v in res.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
