#!/usr/bin/env bash
# One-time setup of the price VM: GCP me-west1 (Tel Aviv), Ubuntu 24.04 LTS, e2-micro.
#   Run on the VM:  sudo bash setup.sh
# Safe to run again (it only adds what is missing and refreshes the systemd units).
#
# What it sets up:
#   - user "prices" (no login, no sudo) that runs the daily job
#   - /opt/supermarket/venv: the pinned Python packages (code only; no price data is kept on the VM)
#   - /etc/supermarket/env: the two tokens, mode 640 - created EMPTY; you type the tokens in on the VM
#   - systemd timers: the daily run (06:30 Israel time, catches up after a reboot) and an hourly disk check (70%)
#   - automatic security updates (unattended-upgrades) with an automatic reboot at 03:30 when one needs it
#   - 2 GB swap (an e2-micro has 1 GB RAM)
#   - journald logs kept on disk, capped at 200 MB
set -euo pipefail

REPO_URL="https://github.com/SegevDataScience/supermarket-prices.git"   # public; read without a token
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get -y -q upgrade
apt-get install -y -q python3 python3-venv git ca-certificates unattended-upgrades time nodejs

echo "== automatic security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat > /etc/apt/apt.conf.d/52supermarket-reboot <<'EOF'
// reboot by itself when a security update needs it; the daily run (06:30) is after this
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "03:30";
EOF

echo "== time zone"
timedatectl set-timezone Asia/Jerusalem

echo "== swap"
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== logs (journald, on disk, max 200 MB)"
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/supermarket.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=200M
EOF
systemctl restart systemd-journald

echo "== user 'prices'"
id prices >/dev/null 2>&1 || useradd --system --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin prices

echo "== code + Python packages (/opt/supermarket)"
install -d -o prices -g prices /opt/supermarket
install -m 755 "$HERE/run.sh" /opt/supermarket/run.sh
install -m 755 "$HERE/disk_check.sh" /opt/supermarket/disk_check.sh
TMP=$(mktemp -d)
git clone -q --depth 1 "$REPO_URL" "$TMP/app"
install -m 644 "$TMP/app/requirements.txt" /opt/supermarket/requirements.txt
install -m 644 "$TMP/app/ops/gh_issue.py" /opt/supermarket/gh_issue.py
rm -rf "$TMP"
if [ ! -x /opt/supermarket/venv/bin/python ]; then
  sudo -u prices python3 -m venv /opt/supermarket/venv
fi
sudo -u prices env PIP_NO_CACHE_DIR=1 /opt/supermarket/venv/bin/pip install -q -r /opt/supermarket/requirements.txt
sha256sum /opt/supermarket/requirements.txt | cut -d' ' -f1 > /opt/supermarket/requirements.sha256
chown prices:prices /opt/supermarket/requirements.sha256

echo "== secrets file (/etc/supermarket/env)"
install -d -m 750 -o root -g prices /etc/supermarket
if [ ! -f /etc/supermarket/env ]; then
  cat > /etc/supermarket/env <<'EOF'
# Typed in on the VM only (sudo nano /etc/supermarket/env). Never paste these anywhere else.
# VM_DATA_TOKEN:   fine-grained token, repository SegevDataScience/supermarket-prices-data ONLY,
#                  permissions Contents: read and write, Issues: read and write.
# VM_DEPLOY_TOKEN: fine-grained token, repository SegevDataScience/supermarket-prices ONLY,
#                  permission Actions: read and write (to start the Pages deploy). Nothing else.
VM_DATA_TOKEN=
VM_DEPLOY_TOKEN=
DATA_REPO=SegevDataScience/supermarket-prices-data
SITE_REPO=SegevDataScience/supermarket-prices
EOF
fi
chown root:prices /etc/supermarket/env
chmod 640 /etc/supermarket/env

echo "== systemd timers"
install -m 644 "$HERE"/systemd/supermarket-daily.service "$HERE"/systemd/supermarket-daily.timer \
               "$HERE"/systemd/supermarket-disk.service "$HERE"/systemd/supermarket-disk.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now supermarket-daily.timer supermarket-disk.timer

echo
echo "Done. Next run:"
systemctl list-timers supermarket-daily.timer --no-pager | sed -n 2p
grep -q '^VM_DATA_TOKEN=.\+' /etc/supermarket/env || echo "Still needed: the tokens in /etc/supermarket/env (sudo nano /etc/supermarket/env)"
