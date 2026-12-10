#!/usr/bin/env bash
# One-time setup so you can reach q from your other devices, and only from them.
#   sudo ./remote/setup.sh
# - SSH: keys or Tailscale identity only (no passwords), no root login, only your user.
# - Firewall: nothing reaches this machine except through Tailscale (and WireGuard, if set up).
# - Tailscale SSH on, and you become Tailscale "operator" so `q` can run `tailscale serve` without sudo.
# Run it again any time; it only (re)writes its own files.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "run with sudo: sudo $0" >&2; exit 1; fi
user="${SUDO_USER:-}"
[ -n "$user" ] && [ "$user" != root ] || { echo "run this with sudo from your own account" >&2; exit 1; }
command -v tailscale >/dev/null || { echo "install Tailscale first: curl -fsSL https://tailscale.com/install.sh | sh" >&2; exit 1; }

say() { printf '\033[38;2;56;189;248m›\033[0m %s\n' "$*"; }

# ---- SSH: no passwords, no root, only you ---------------------------------------------
if [ -d /etc/ssh/sshd_config.d ]; then
  say "Locking down SSH (keys only, no root, only $user)"
  cat > /etc/ssh/sshd_config.d/10-q-remote.conf <<EOF
# written by qcli remote/setup.sh
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers $user
X11Forwarding no
MaxAuthTries 3
EOF
  sshd -t
  systemctl reload ssh 2>/dev/null || systemctl restart ssh.socket 2>/dev/null || true
fi

# ---- Tailscale: SSH by tailnet identity, and let you manage `tailscale serve` -------------
say "Turning on Tailscale SSH and making $user the Tailscale operator"
tailscale set --ssh --operator="$user"

# ---- Firewall: only private networks get in ----------------------------------------------
if ! command -v ufw >/dev/null; then
  say "Installing ufw"
  apt-get install -y ufw >/dev/null
fi
say "Firewall: block incoming connections except through Tailscale/WireGuard"
ufw --force default deny incoming >/dev/null
ufw --force default allow outgoing >/dev/null
ufw allow in on tailscale0 comment "Tailscale (your devices only)" >/dev/null
ufw allow 41641/udp comment "Tailscale direct connections" >/dev/null
ufw allow in on wg0 to any port 22 proto tcp comment "SSH over WireGuard" >/dev/null
ufw allow in on wg0 to any port 8765 proto tcp comment "q web over WireGuard" >/dev/null
ufw allow 5353/udp comment "local device discovery (printers, casting)" >/dev/null
ufw --force enable >/dev/null
ufw status verbose | sed -n '1,4p'

cat <<EOF

Done. Next, as yourself (no sudo):
  q --web-install                                       # keep the web page running
  tailscale serve --bg --https=443 http://127.0.0.1:8765 # private HTTPS link for your devices
EOF
