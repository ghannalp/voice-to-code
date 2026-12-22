#!/usr/bin/env bash
# Configure Syncthing to talk only to one peer over Tailscale and share one folder.
# Usage: configure-syncthing.sh <my-tailscale-ip> <peer-name> <peer-device-id> <peer-tailscale-ip> <folder-path>
# Device IDs are not secret, but keep them out of the public repo anyway: pass them as arguments.
set -euo pipefail
my_ip=$1 peer_name=$2 peer_id=$3 peer_ip=$4 folder=$5
st() { "$HOME/.local/bin/syncthing" cli "$@"; }

# Network: listen only on the Tailscale address; no public discovery, relays, NAT,
# usage reports, crash reports or self-updates (updates are verified by hand).
st config options global-ann-enabled set false
st config options local-ann-enabled set false
st config options relays-enabled set false
st config options natenabled set false
st config options auto-upgrade-intervalh set 0
st config options start-browser set false
# Not settable through the CLI: use the localhost REST API.
key=$(st config gui apikey get)
curl -fsS -X PATCH -H "X-API-Key: $key" http://127.0.0.1:8384/rest/config/options \
  -d "{\"listenAddresses\": [\"tcp://$my_ip:22000\"], \"urAccepted\": -1, \"crashReportingEnabled\": false}" >/dev/null

# Peer, reachable only at its Tailscale address.
grep -q "$peer_id" <<<"$(st config devices list)" || \
  st config devices add --device-id "$peer_id" --name "$peer_name" --addresses "tcp://$peer_ip:22000"

# Shared folder: same id on both sides. Deleted/overwritten files are kept 30 days in .stversions.
mkdir -p "$folder"
if ! grep -qx desktop-claude <<<"$(st config folders list)"; then
  st config folders add --id desktop-claude --label "Desktop/claude" --path "$folder"
fi
grep -q "$peer_id" <<<"$(st config folders desktop-claude devices list)" || \
  st config folders desktop-claude devices add --device-id "$peer_id"
st config folders desktop-claude versioning type set trashcan
st config folders desktop-claude versioning params add cleanoutDays 30 2>/dev/null || true
install -m644 "$(dirname "$0")/stignore" "$folder/.stignore"
echo "configured: $folder <-> $peer_name ($peer_ip)"
