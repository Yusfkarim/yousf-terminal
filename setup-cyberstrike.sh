#!/bin/bash
# First-boot install of the CyberStrike GUI (Linux x64) onto the persistent
# /data volume. The ~237MB binary + 35MB web bundle would push the rootfs
# image over Fly's 8 GiB unpack limit, so it lives on the volume like the
# Chrome/OpenCode/Cursor runtimes and survives redeploys. The GitHub release
# tarball is not sign-in gated (only the website's .deb/.rpm links are).
set -eu
DEST="${CYBERSTRIKE_INSTALL_DIR:-/data/development-tools/opt/cyberstrike}"
TGZ="/data/cyberstrike.tar.gz"
URL="https://github.com/CyberStrikeus/CyberStrike/releases/download/v2.0.0/cyberstrike-linux-x64.tar.gz"
SHA="694406f0952a90438aa244abb087dc324ef135cc471c57bbb5ef035543f11f75"
if [ -x "$DEST/cyberstrike" ]; then
  echo "[cyberstrike] already installed at $DEST"
  exit 0
fi
echo "[cyberstrike] fetching $URL ..."
curl -fsSL --retry 3 --retry-all-errors -o "$TGZ" "$URL"
echo "$SHA  $TGZ" | sha256sum -c -
rm -rf "$DEST"; mkdir -p "$DEST"
tar -xzf "$TGZ" -C "$DEST"
rm -f "$TGZ"
strip "$DEST/cyberstrike" 2>/dev/null || true
chmod -R a+rX "$DEST"
echo "[cyberstrike] installed to $DEST"
