#!/bin/bash
# Build a Tailscale systemd-sysext for SteamOS from the official static build.
# Usage: ./build.sh <version>   (e.g. 1.106.6) -> creates ./out/ ; copy out/ to the Deck and run
#        sudo bash out/install.sh
# Scan the downloaded tarball for viruses before installing (see project rules).
set -euo pipefail
V="${1:?usage: build.sh <version>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/out"; TMP="$(mktemp -d)"
cd "$TMP"
curl -fsSLO "https://pkgs.tailscale.com/stable/tailscale_${V}_amd64.tgz"
want="$(curl -fsSL "https://pkgs.tailscale.com/stable/tailscale_${V}_amd64.tgz.sha256")"
echo "$want  tailscale_${V}_amd64.tgz" | sha256sum -c -
tar xzf "tailscale_${V}_amd64.tgz"
rm -rf "$OUT"; B="$OUT/tailscale"
mkdir -p "$B/usr/bin" "$B/usr/sbin" "$B/usr/lib/extension-release.d"
cp "tailscale_${V}_amd64/tailscale" "$B/usr/bin/"
cp "tailscale_${V}_amd64/tailscaled" "$B/usr/sbin/"
printf 'ID=_any\nEXTENSION_RELOAD_MANAGER=1\n' > "$B/usr/lib/extension-release.d/extension-release.tailscale"
cp "tailscale_${V}_amd64/systemd/tailscaled.defaults" "$OUT/"
cp "$HERE/tailscaled.service" "$HERE/install.sh" "$OUT/"
echo "built $OUT (tarball kept in $TMP for scanning)"
