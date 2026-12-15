#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu 24.04 Hetzner server. Run as root:
#   scp deploy/production/server-setup.sh root@<server-ip>:
#   ssh root@<server-ip> 'bash server-setup.sh "<CI deploy public key>"'
# Installs Docker, creates the `deploy` user CI connects as, hardens SSH, enables the
# firewall, swap, automatic security updates, and nightly backup/retention jobs.
set -euo pipefail

DEPLOY_KEY="${1:?usage: server-setup.sh '<ssh-ed25519 public key for GitHub Actions>'}"
export DEBIAN_FRONTEND=noninteractive

echo "==> Packages"
apt-get update -q
apt-get -y -q upgrade
apt-get -y -q install ca-certificates curl ufw fail2ban unattended-upgrades rsync

echo "==> Docker (official repository)"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
	>/etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get -y -q install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

echo "==> deploy user"
id deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
usermod -aG docker deploy
install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
touch /home/deploy/.ssh/authorized_keys
grep -qxF "$DEPLOY_KEY" /home/deploy/.ssh/authorized_keys || echo "$DEPLOY_KEY" >>/home/deploy/.ssh/authorized_keys
chown deploy:deploy /home/deploy/.ssh/authorized_keys
chmod 600 /home/deploy/.ssh/authorized_keys
install -d -m 750 -o deploy -g deploy /opt/aegis /opt/aegis/logs

echo "==> SSH: keys only"
cat >/etc/ssh/sshd_config.d/10-aegis.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
sshd -t
# Ubuntu 24.04 socket-activates sshd, which reads the config on each new connection.
systemctl try-reload-or-restart ssh.service

echo "==> Firewall: SSH, HTTP, HTTPS"
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable
systemctl enable --now fail2ban

echo "==> Swap (2 GB)"
if ! swapon --show | grep -q /swapfile; then
	fallocate -l 2G /swapfile
	chmod 600 /swapfile
	mkswap /swapfile
	swapon /swapfile
	echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi
echo 'vm.swappiness=10' >/etc/sysctl.d/99-aegis.conf
sysctl -q --system

echo "==> Automatic security updates"
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> Nightly jobs"
cat >/etc/cron.d/aegis <<'EOF'
30 2 * * * deploy cd /opt/aegis && bin/backup >>logs/backup.log 2>&1
0 3 * * * deploy cd /opt/aegis && bin/aegis audit-retention >>logs/retention.log 2>&1
EOF

echo
echo "Done. Next, as the deploy user:"
echo "  ssh deploy@<server-ip>   # then copy env.example into place and run bin/init-env (see docs)"
