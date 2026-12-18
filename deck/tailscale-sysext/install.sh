#!/bin/bash
# Install Tailscale on SteamOS as a systemd-sysext (survives OS updates). Run with sudo.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p /var/lib/extensions
rm -rf /var/lib/extensions/tailscale
cp -a tailscale /var/lib/extensions/
chown -R root:root /var/lib/extensions/tailscale
[ -f /etc/default/tailscaled ] || install -m644 tailscaled.defaults /etc/default/tailscaled
install -m644 tailscaled.service /etc/systemd/system/tailscaled.service
systemctl enable systemd-sysext.service
systemd-sysext refresh
systemctl daemon-reload
systemctl enable --now tailscaled
tailscale version
echo OK
