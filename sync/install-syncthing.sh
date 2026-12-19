#!/usr/bin/env bash
# Install a verified Syncthing binary as a systemd user service.
# Usage: install-syncthing.sh /path/to/syncthing
# Verify the release (GPG signature + SHA-256 + virus scan) before running this.
set -euo pipefail
src=${1:?path to the syncthing binary}

install -Dm755 "$src" "$HOME/.local/bin/syncthing"
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/syncthing.service" <<'UNIT'
[Unit]
Description=Syncthing (voice-to-code: Desktop/claude sync over Tailscale)
StartLimitIntervalSec=60
StartLimitBurst=4

[Service]
# No default ~/Sync folder; GUI/API only on localhost.
Environment=STNODEFAULTFOLDER=1
ExecStart=%h/.local/bin/syncthing serve --no-browser --no-restart --gui-address=127.0.0.1:8384
Restart=on-failure
RestartSec=5
SuccessExitStatus=3 4
RestartForceExitStatus=3 4
# Stay out of the way of games and the desktop.
Nice=19
IOSchedulingClass=best-effort
IOSchedulingPriority=7
MemoryMax=1G
SystemCallArchitectures=native
MemoryDenyWriteExecute=true
NoNewPrivileges=true

[Install]
WantedBy=default.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now syncthing.service
sleep 3
"$HOME/.local/bin/syncthing" --version
echo "Device ID: $("$HOME/.local/bin/syncthing" device-id 2>/dev/null || "$HOME/.local/bin/syncthing" cli show system | grep -o '"myID": *"[^"]*"')"
