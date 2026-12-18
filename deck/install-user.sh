#!/bin/bash
# Install the voice-to-code helper scripts and user timers on the Steam Deck (no sudo).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
mkdir -p ~/.local/bin ~/.config/systemd/user
install -m755 bin/* ~/.local/bin/
install -m644 systemd/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now check-tailscale.timer
echo OK
