#!/usr/bin/env bash
# Hourly: open an issue when the VM disk is 70% full or more; close it when it is back under.
set -uo pipefail
LIMIT=70
USED=$(df --output=pcent / | tail -1 | tr -dc '0-9')
PY=/opt/supermarket/venv/bin/python
T="VM disk ${LIMIT}% full"
if [ "$USED" -ge "$LIMIT" ]; then
  echo "disk ${USED}% used (limit ${LIMIT}%)"
  GH_TOKEN="$VM_DATA_TOKEN" "$PY" /opt/supermarket/gh_issue.py --repo "$DATA_REPO" open "$T" \
    "The VM disk is ${USED}% used ($(df -h --output=used,size / | tail -1)). Check with: sudo du -xh / --max-depth=2 | sort -h | tail; the run folder is private to the job and removed when it stops."
else
  GH_TOKEN="$VM_DATA_TOKEN" "$PY" /opt/supermarket/gh_issue.py --repo "$DATA_REPO" close "$T" "Disk back to ${USED}%."
fi
