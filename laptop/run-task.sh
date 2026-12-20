#!/bin/bash
# Forced command for the Deck's key (see install.sh): the Deck can only start this script.
# Reads one confirmed spoken task on stdin, runs Claude Code on this laptop with it, prints Claude's JSON.
set -u
SHARE="$HOME/.local/share/voice-to-code"
task=$(head -c 8000)
[ -n "${task//[[:space:]]/}" ] || { echo '{"is_error":true,"result":"empty task"}'; exit 1; }
# Reach the logged-in desktop session (screen, sound, notifications) from the SSH login.
uid=$(id -u)
export XDG_RUNTIME_DIR="/run/user/$uid"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export DISPLAY="${DISPLAY:-:0}"
for w in "$XDG_RUNTIME_DIR"/wayland-*; do case "$w" in *.lock) ;; *) [ -S "$w" ] && export WAYLAND_DISPLAY="${w##*/}" && break;; esac; done
cd "$HOME" || exit 1
mkdir -p "$SHARE/logs"
log="$SHARE/logs/$(date +%Y%m%d-%H%M%S).log"
printf '%s\n' "$task" > "$log"
exec timeout 1500 "$HOME/.local/bin/claude" -p "$task

$(cat "$SHARE/laptop_task.md")" \
  --output-format json --model sonnet --permission-mode bypassPermissions \
  --json-schema '{"type":"object","properties":{"summary_tr":{"type":"string"}},"required":["summary_tr"]}' \
  < /dev/null 2>>"$log"
