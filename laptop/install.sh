#!/bin/bash
# Laptop side of "laptop tasks": lets the Deck's dedicated key start run-task.sh over Tailscale, nothing else.
# Usage: sudo bash install.sh <deck-public-key-file> <deck-tailscale-ip>
# Installs openssh-server (key login only, Tailscale only) and the forced-command key for the invoking user.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
pub=$1; deck_ip=$2
user=${SUDO_USER:?run with sudo from your own account}
home=$(getent passwd "$user" | cut -d: -f6)
here=$(cd "$(dirname "$0")" && pwd)

apt-get install -y openssh-server
cat > /etc/ssh/sshd_config.d/10-voice-to-code.conf <<CONF
# voice-to-code: key login only, only the desktop user
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers $user
CONF
sshd -t
# Firewall: SSH only from the Tailscale interface
if command -v ufw >/dev/null; then
  ufw allow in on tailscale0 to any port 22 proto tcp comment 'voice-to-code ssh over tailscale'
fi
systemctl enable --now ssh
systemctl reload ssh || systemctl restart ssh

# Scripts live outside the synced Desktop/claude folder, so the Deck cannot change what its key runs.
sudo -u "$user" bash -s "$here" "$home" <<'SH'
set -euo pipefail
here=$1; home=$2
mkdir -p "$home/.local/bin" "$home/.local/share/voice-to-code" "$home/.ssh"
install -m 755 "$here/run-task.sh" "$home/.local/bin/voice-to-code-laptop-task"
install -m 644 "$here/laptop_task.md" "$home/.local/share/voice-to-code/laptop_task.md"
chmod 700 "$home/.ssh"
SH
key=$(cat "$pub")
line="restrict,from=\"$deck_ip\",command=\"$home/.local/bin/voice-to-code-laptop-task\" $key"
ak="$home/.ssh/authorized_keys"
touch "$ak"; grep -v 'voice-to-code brain on deck' "$ak" > "$ak.new" || true
echo "$line" >> "$ak.new"; mv "$ak.new" "$ak"
chown "$user:$user" "$ak"; chmod 600 "$ak"
echo "OK: ssh ready (key only, tailscale0), Deck key limited to voice-to-code-laptop-task"
