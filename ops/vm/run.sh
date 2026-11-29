#!/usr/bin/env bash
# The daily run on the VM (started by supermarket-daily.timer, as user "prices").
# Everything it works on lives in one temporary folder that is deleted at the end, success or not:
# the code is cloned fresh, the last good state is restored from the private data repo, and the results
# (site bundle, history, health, log) go back to the private repo. Nothing stays on the VM.
set -uo pipefail

REPO_URL="https://github.com/SegevDataScience/supermarket-prices.git"
: "${VM_DATA_TOKEN:?missing in /etc/supermarket/env}" "${DATA_REPO:?}" "${SITE_REPO:?}"

RUN=$(mktemp -d /var/tmp/supermarket-run.XXXXXX)
trap 'rm -rf "$RUN"' EXIT
export HOME="$RUN/home" PIP_NO_CACHE_DIR=1 PYTHONIOENCODING=utf-8 PYTHONDONTWRITEBYTECODE=1
export IL_SUPERMARKETS_CACHE="$RUN/cache"                       # the per-store price files of this run
mkdir -p "$HOME" "$IL_SUPERMARKETS_CACHE"
PY=/opt/supermarket/venv/bin/python
GHI=/opt/supermarket/gh_issue.py                                # replaced by the fresh copy after the clone
issue() { GH_TOKEN="$VM_DATA_TOKEN" "$PY" "$GHI" --repo "$DATA_REPO" "$@" || true; }

echo "== $(date -Is) start on $(hostname), disk free: $(df -h --output=avail / | tail -1 | tr -d ' ')"

# 1. the code, fresh (public repo, no token)
if ! git clone -q --depth 1 "$REPO_URL" "$RUN/app"; then
  issue open "Daily run failed (VM)" "Could not clone the code from GitHub at $(date -Is)."
  exit 1
fi
cd "$RUN/app"
GHI="$RUN/app/ops/gh_issue.py"
echo "code: $(git log -1 --format='%h %s')"

# 2. Python packages: reinstall only when requirements.txt changed
NEW=$(sha256sum requirements.txt | cut -d' ' -f1)
if [ "$NEW" != "$(cat /opt/supermarket/requirements.sha256 2>/dev/null)" ]; then
  echo "requirements.txt changed: installing"
  /opt/supermarket/venv/bin/pip install -q -r requirements.txt && echo "$NEW" > /opt/supermarket/requirements.sha256
fi

# 3. the pipeline (download -> build -> checks -> history + publish); time and peak memory are logged
export IL_SUPERMARKET_PLUGIN_DIR="$RUN/app/vendor/il-supermarket-compare" IL_SUPERMARKET_WORK_DIR="$RUN/work"
/usr/bin/time -f "pipeline: %e s wall, peak memory %M KB" "$PY" -B ops/pipeline.py --runner vm --work "$RUN/work"
RC=$?

echo "== $(date -Is) end, exit $RC, swap used: $(free -m | awk '/Swap/ {print $3}') MB"
# (the pipeline opens/closes its own issues: run failed, stale chains, backup failed, ...)
if [ $RC -ne 0 ]; then
  issue open "Daily run failed (VM)" "The VM run ended with exit code $RC at $(date -Is). Log: journalctl -u supermarket-daily on the VM, or the run log in the data repo."
fi
exit $RC
