#!/bin/bash
# Desktop Mode: add a "Claude Code" launcher (desktop icon + taskbar pin) and a ~/claude work folder.
# ~/Desktop/claude is the Syncthing copy of the laptop's Desktop/claude (see sync/); ~/claude points to it.
set -euo pipefail
mkdir -p ~/Desktop/claude ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
cat > ~/.local/bin/claude-deck <<'X'
#!/bin/bash
# Desktop Mode: add a "Claude Code" launcher (desktop icon + taskbar pin) and a ~/claude work folder.
# Open Claude Code (inside the ubuntu distrobox) in a Konsole window, working in ~/claude.
exec konsole --workdir "$HOME/claude" -e distrobox enter ubuntu -- bash -lc 'cd ~/claude && claude; exec bash'
X
chmod +x ~/.local/bin/claude-deck
cat > ~/.local/share/icons/hicolor/scalable/apps/claude-code.svg <<'X'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#D97757"/><text x="32" y="45" font-family="sans-serif" font-size="38" font-weight="bold" fill="#fff" text-anchor="middle">C</text></svg>
X
cat > ~/.local/share/applications/claude-code.desktop <<X
[Desktop Entry]
Type=Application
Name=Claude Code
Comment=Claude Code in the ubuntu distrobox (~/claude)
Exec=$HOME/.local/bin/claude-deck
Icon=$HOME/.local/share/icons/hicolor/scalable/apps/claude-code.svg
Terminal=false
Categories=Development;
X
install -m755 ~/.local/share/applications/claude-code.desktop ~/Desktop/claude-code.desktop
[ -L ~/claude ] || [ ! -e ~/claude ] && ln -sfn ~/Desktop/claude ~/claude
export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus
update-desktop-database ~/.local/share/applications 2>/dev/null || true
qdbus org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript '
var add = "applications:claude-code.desktop";
panels().forEach(function(p){ p.widgets().forEach(function(w){
  if (/tasks|taskmanager/.test(w.type)) {
    w.currentConfigGroup = ["General"];
    var l = w.readConfig("launchers", "");
    if (typeof l === "string") l = l.length ? l.split(",") : [];
    if (l.indexOf(add) < 0) { l.push(add); w.writeConfig("launchers", l); }
    print("launchers: " + l.join(","));
  }
});});'
