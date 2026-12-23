#!/usr/bin/env bash
# Prepares a new Ubuntu server once. Safe to run again.   sudo bash setup-server.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run it with sudo."; exit 1; }
. /etc/os-release; [ "$ID" = ubuntu ] || { echo "This is written for Ubuntu."; exit 1; }
export DEBIAN_FRONTEND=noninteractive
owner="${SUDO_USER:-root}"

apt-get update -q
apt-get install -yq sudo docker.io docker-compose-v2 docker-buildx unattended-upgrades curl

# Logging in needs the key file; passwords are not accepted. Refused while there is no key, or nobody could get back in.
home="$(getent passwd "$owner" | cut -d: -f6)"
[ -s "$home/.ssh/authorized_keys" ] || { echo "No key in $home/.ssh/authorized_keys: stopping before passwords are turned off."; exit 1; }
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n' > /etc/ssh/sshd_config.d/00-keys-only.conf
mkdir -p /run/sshd && sshd -t && systemctl reload ssh

# Security updates by themselves, with a restart at night when one needs it (02:00 UTC). The shops start again on their own.
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "02:00";\n' > /etc/apt/apt.conf.d/52shops-reboot
systemctl enable --now docker unattended-upgrades

# Room for a busy moment on a small server.
if [ -z "$(swapon --show --noheadings)" ] && [ ! -e /swapfile ]; then
  if fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  else rm -f /swapfile; echo "No swap here; going on without it."; fi
fi

usermod -aG docker "$owner"
install -d -o "$owner" -m 750 /opt/shops /opt/shops/sites /opt/shops/clients
install -d -m 755 /opt/shop-data
docker network inspect shops >/dev/null 2>&1 || docker network create shops >/dev/null
echo "Ready. Listening to the outside:"; ss -Htln | awk '{print $4}' | grep -v '^127\.\|^\[::1\]' | sort -u
