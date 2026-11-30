"""Watchdog (GitHub Actions, every 3 hours): is the VM alive, is the site fresh, is it time for the weekly heartbeat?

    DATA_TOKEN=... python ops/watchdog.py            -> opens/closes issues; prints run_fallback=true|false
                                                        (also to $GITHUB_OUTPUT for the workflow)

Rules (heartbeat.json on the private repo's control branch, written by ops/pipeline.py):
  VM's last successful run > 24 h ago                -> issue "VM down" + the Actions fallback run (unless any runner
                                                        succeeded in the last 20 h: one fallback run a day, no duplicates;
                                                        the pipeline's lock also stops two runs at once)
  VM succeeded within 24 h                           -> "VM down" closed (the VM has taken over again)
  no successful run (any runner) for > 4 days        -> issue "No publish for more than 4 days"
  Monday, the first check after 06:00 UTC            -> "Weekly heartbeat YYYY-Www" opened with a summary and closed
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gh_issue  # noqa: E402
from pipeline import GitHubStore  # noqa: E402

VM_DOWN_H, FALLBACK_GAP_H, NO_PUBLISH_H, RELAY_STALE_H = 24, 20, 96, 48


def age_h(ts, now):
    return (now - datetime.fromisoformat(ts)).total_seconds() / 3600 if ts else 1e9


def decide(hb, now):
    """-> (vm_down, run_fallback, no_publish, vm_age_h, last_ok_age_h)."""
    hb = hb or {}
    vm_age = age_h(hb.get("vm_last_ok"), now)
    ok_age = age_h((hb.get("last_ok") or {}).get("at"), now)
    vm_down = vm_age > VM_DOWN_H
    return vm_down, vm_down and ok_age > FALLBACK_GAP_H, ok_age > NO_PUBLISH_H, vm_age, ok_age


def main():
    now = datetime.now(timezone.utc)
    repo = os.environ.get("DATA_REPO", "SegevDataScience/supermarket-prices-data")
    store = GitHubStore(repo, os.environ["DATA_TOKEN"])
    hb, _ = store.get_control("heartbeat.json")
    flags, _ = store.get_control("flags.json")
    vm_down, fallback, stale, vm_age, ok_age = decide(hb, now)
    if not (flags or {}).get("vm_enabled"):  # no VM yet: no "VM down" alert, no fallback run, no stale alert
        vm_down = fallback = stale = False
    os.environ["GH_TOKEN"] = os.environ["DATA_TOKEN"]

    def issue(title, is_open, body):
        gh_issue.main(["--repo", repo, "open" if is_open else "close", title, body])

    fmt = lambda h: "never" if h > 1e8 else f"{h:.0f} h ago"  # noqa: E731
    issue("VM down", vm_down, f"The VM's last successful run was {fmt(vm_age)}. GitHub Actions runs the daily pipeline "
          "for the chains reachable from abroad; the 4 Israel-only chains keep their last good data (dates shown on the "
          "site, the stale rules apply)." if vm_down else "The VM is running again and has taken over.")
    # the PC relay (Israel-only chains): its heartbeat older than 48 h -> those chains run on last good data
    rhb, _ = store.get_control("relay-heartbeat.json")
    r_age = age_h((rhb or {}).get("at"), now) if (rhb or {}).get("ok") else 1e9
    if rhb is not None:
        issue("Relay data stale (PC off)", r_age > RELAY_STALE_H,
              f"The PC relay's last successful run was {fmt(r_age)}. Carrefour, Victory, Mahsanei HaShuk and Hazi Hinam "
              "use the Kaggle mirror (if its gate passes) or their last good data (<= 7 days, then excluded with a notice). "
              "Turn the PC on / log in; the relay catches up by itself." if r_age > RELAY_STALE_H else "The relay is running again.")
    issue("No publish for more than 4 days", stale, f"The last successful run was {fmt(ok_age)}." if stale else "Publishing again.")
    if now.weekday() == 0 and 6 <= now.hour < 9:
        week = now.strftime("%G-W%V")
        body = (f"Monitoring is alive. VM last OK: {fmt(vm_age)}; last successful publish: {fmt(ok_age)}.\n"
                f"Heartbeat: ```{json.dumps(hb or {}, indent=1)[:2500]}```")
        issue(f"Weekly heartbeat {week}", True, body)
        issue(f"Weekly heartbeat {week}", False, "Closed automatically (this issue is the weekly e-mail).")
    print(f"run_fallback={'true' if fallback else 'false'}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"run_fallback={'true' if fallback else 'false'}\n")


if __name__ == "__main__":
    main()
