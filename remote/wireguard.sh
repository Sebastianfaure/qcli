#!/usr/bin/env bash
# Self-hosted WireGuard: your own encrypted tunnel to this machine, no third party involved.
#   sudo ./remote/wireguard.sh ENDPOINT DEVICE [DEVICE...]
#   e.g. sudo ./remote/wireguard.sh myhome.duckdns.org phone work-laptop
# ENDPOINT is how the internet reaches this machine: your home's public IP or a dynamic-DNS
# name, with UDP 51820 forwarded to this computer in your router. Run again to add devices.
# Devices only reach this machine (10.77.0.1); the rest of their traffic is untouched.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "run with sudo: sudo $0 ENDPOINT DEVICE..." >&2; exit 1; fi
[ $# -ge 2 ] || { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
user="${SUDO_USER:-root}"
home="$(getent passwd "$user" | cut -d: -f6)"
endpoint="$1"; shift
port=51820
conf=/etc/wireguard/wg0.conf
out="$home/.config/qcli/wireguard"

command -v wg >/dev/null || apt-get install -y wireguard-tools >/dev/null
command -v qrencode >/dev/null || apt-get install -y qrencode >/dev/null || true
umask 077
mkdir -p /etc/wireguard "$out"
chown "$user": "$out" "$(dirname "$out")"

if [ ! -f "$conf" ]; then
  key="$(wg genkey)"
  printf '[Interface]\n# written by qcli remote/wireguard.sh\nAddress = 10.77.0.1/24\nListenPort = %s\nPrivateKey = %s\n' \
    "$port" "$key" > "$conf"
fi
server_pub="$(grep -m1 '^PrivateKey' "$conf" | cut -d= -f2- | tr -d ' ' | wg pubkey)"

for name in "$@"; do
  case "$name" in *[!A-Za-z0-9_-]*|'') echo "skip '$name': use letters, digits, - and _" >&2; continue ;; esac
  if grep -q "^# device: $name\$" "$conf"; then echo "'$name' already exists: $out/$name.conf"; continue; fi
  n=2; while grep -q "AllowedIPs = 10.77.0.$n/32" "$conf"; do n=$((n + 1)); done
  [ "$n" -lt 255 ] || { echo "no addresses left" >&2; exit 1; }
  key="$(wg genkey)"; pub="$(printf %s "$key" | wg pubkey)"; psk="$(wg genpsk)"
  printf '\n[Peer]\n# device: %s\nPublicKey = %s\nPresharedKey = %s\nAllowedIPs = 10.77.0.%s/32\n' \
    "$name" "$pub" "$psk" "$n" >> "$conf"
  cat > "$out/$name.conf" <<EOF
[Interface]
PrivateKey = $key
Address = 10.77.0.$n/32

[Peer]
PublicKey = $server_pub
PresharedKey = $psk
Endpoint = $endpoint:$port
AllowedIPs = 10.77.0.1/32
PersistentKeepalive = 25
EOF
  chown "$user": "$out/$name.conf"
  echo; echo "── $name → 10.77.0.$n   config: $out/$name.conf"
  if command -v qrencode >/dev/null; then
    echo "Scan with the WireGuard app (Add tunnel → Scan from QR code):"
    qrencode -t ansiutf8 < "$out/$name.conf"
  fi
done

if command -v ufw >/dev/null; then ufw allow $port/udp comment "WireGuard" >/dev/null; fi
if systemctl is-active --quiet wg-quick@wg0; then
  wg syncconf wg0 <(wg-quick strip wg0)
else
  systemctl enable --now wg-quick@wg0
fi
cat <<EOF

WireGuard is up on 10.77.0.1, port $port/udp.
In your router, forward UDP $port to this computer, or devices can't connect from outside.
Over the tunnel:  ssh $user@10.77.0.1   ·   http://10.77.0.1:8765 (after: q --web-install --bind 127.0.0.1 --bind 10.77.0.1)
Device configs hold private keys: move them to the device, then delete them from $out.
EOF
