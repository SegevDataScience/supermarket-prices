"""Open or close one automatic GitHub issue by its title - never a duplicate.

    GH_TOKEN=... python ops/gh_issue.py --repo OWNER/NAME open  "VM down" "details..."
    GH_TOKEN=... python ops/gh_issue.py --repo OWNER/NAME close "VM down" "recovered at ..."

open:  if an open issue with this exact title (label "auto") exists, adds a comment at most once a day; otherwise creates it.
close: if such an issue is open, comments and closes it; otherwise does nothing.
Standard library only (runs before/without the pinned packages). The token is read from the environment, never printed.
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
LABEL = "auto"


def call(method, path, body=None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                                          "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                          "User-Agent": "supermarket-prices-ops"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data else None


def find_open(repo, title):
    for page in range(1, 6):
        issues = call("GET", f"/repos/{repo}/issues?state=open&labels={LABEL}&per_page=100&page={page}")
        for i in issues:
            if i["title"] == title and "pull_request" not in i:
                return i
        if len(issues) < 100:
            return None
    return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("action", choices=["open", "close"])
    ap.add_argument("title")
    ap.add_argument("body", nargs="?", default="")
    a = ap.parse_args(argv)
    if not os.environ.get("GH_TOKEN"):
        sys.exit("GH_TOKEN is not set")
    now = datetime.now(timezone.utc)
    issue = find_open(a.repo, a.title)
    if a.action == "open":
        if issue is None:
            new = call("POST", f"/repos/{a.repo}/issues", {"title": a.title, "body": a.body, "labels": [LABEL]})
            print(f"opened #{new['number']}: {a.title}")
        elif (now - datetime.fromisoformat(issue["updated_at"].replace("Z", "+00:00"))).total_seconds() > 20 * 3600:
            call("POST", f"/repos/{a.repo}/issues/{issue['number']}/comments", {"body": "Still happening: " + a.body})
            print(f"still open #{issue['number']} (commented)")
        else:
            print(f"still open #{issue['number']}")
    elif issue is not None:
        call("POST", f"/repos/{a.repo}/issues/{issue['number']}/comments", {"body": a.body or "Resolved."})
        call("PATCH", f"/repos/{a.repo}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        print(f"closed #{issue['number']}: {a.title}")


if __name__ == "__main__":
    main()
