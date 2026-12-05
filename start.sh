#!/bin/bash
# Per-app web icons (yousf1/yousf2 run the same image with different art).
set -e
APP="${FLY_APP_NAME:-yousf1}"
ICONS_SRC="/usr/share/app-icons/${APP}"
if [ ! -d "$ICONS_SRC" ]; then ICONS_SRC="/usr/share/app-icons/yousf1"; fi
mkdir -p /app/static/icons
cp -f "$ICONS_SRC"/icon-192.png "$ICONS_SRC"/icon-512.png "$ICONS_SRC"/icon-maskable-512.png \
       "$ICONS_SRC"/apple-touch-icon.png "$ICONS_SRC"/favicon-32.png "$ICONS_SRC"/favicon-64.png \
       /app/static/icons/ 2>/dev/null || true
cp -f "$ICONS_SRC"/icon-orca.png /app/static/icon-orca.png 2>/dev/null || true
set +e
# --- Chrome + OpenCode Desktop: installed into /data on first boot ---
# Both are large (~450MB / ~800MB) and would push the rootfs image over Fly's
# 8 GiB uncompressed limit (machines get reverted to the previous image).
# Installed onto the persistent /data volume at first boot, in the background,
# like the Cursor/agy runtimes; the volume survives redeploys.
CR=/data/chrome-runtime
OR_=/data/opencode-runtime
# Synchronous symlinks (targets appear a few seconds later; dangling until then)
[ ! -e /usr/bin/google-chrome ] && ln -sf "$CR/opt/google/chrome/chrome" /usr/bin/google-chrome
[ ! -e /usr/bin/chromium ] && ln -sf /usr/bin/google-chrome /usr/bin/chromium
[ ! -e /usr/local/bin/opencode-desktop ] && ln -sf "$OR_/opt/OpenCode/ai.opencode" /usr/local/bin/opencode-desktop
[ ! -e /usr/local/bin/microsoft-edge ] && ln -sf /data/edge-runtime/opt/microsoft/msedge/msedge /usr/local/bin/microsoft-edge
(
  if [ ! -x "$CR/opt/google/chrome/chrome" ]; then
    echo "[first-boot] fetching google-chrome-stable_current_amd64.deb ..."
    mkdir -p "$CR"
    curl -fL --retry 3 --retry-all-errors -o /data/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
      && dpkg-deb -x /data/chrome.deb "$CR" && rm -f /data/chrome.deb \
      && find "$CR/opt/google/chrome/locales" -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete \
      && chmod -R a+rX "$CR" \
      && echo "[first-boot] chrome installed to $CR" || echo "[first-boot] CHROME INSTALL FAILED (browser tools will be unavailable)"
  fi
  if [ ! -x "$OR_/opt/OpenCode/ai.opencode" ]; then
    echo "[first-boot] fetching opencode-desktop deb ..."
    mkdir -p "$OR_"
    curl -fL --retry 3 --retry-all-errors -o /data/opencode-desktop.deb https://opencode.ai/update/api/latest/desktop/opencode/opencode-desktop-linux-amd64.deb \
      && echo 'c9c7908840a114325bffe2b446280f220fe955d7f74feec0bc71fe1c42945d8a  /data/opencode-desktop.deb' | sha256sum -c - \
      && dpkg-deb -x /data/opencode-desktop.deb "$OR_" \
      && find "$OR_/opt/OpenCode/locales" -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete \
      && chmod -R a+rX "$OR_" \
      && rm -f /data/opencode-desktop.deb \
      && echo "[first-boot] opencode-desktop installed to $OR_" \
      || { echo "[first-boot] OPENCODE-DESKTOP INSTALL FAILED (pin mismatch or network) — desktop unavailable until next image bump"; rm -f /data/opencode-desktop.deb; }
  fi
) >> /data/first-boot-install.log 2>&1 &
# CyberStrike GUI (Electron, ~237MB): same story as Chrome/OpenCode — installed
# onto the persistent /data volume at first boot so the rootfs image stays
# under Fly's 8 GiB unpack limit. The desktop launcher waits for the binary.
if [ ! -x /data/development-tools/opt/cyberstrike/cyberstrike ]; then
  ( bash /app/setup-cyberstrike.sh >> /data/first-boot-install.log 2>&1 ) &
fi
# Restore apt packages saved in /data/apt.txt (persistent installs)
if [ -f /data/apt.txt ] && [ -s /data/apt.txt ]; then
  apt-get update -qq
  xargs -a /data/apt.txt apt-get install -y
fi
mkdir -p /data/ubuntu-desktop
bash /app/tailscale-start.sh >> /data/tailscale-service.log 2>&1 &
mkdir -p /data/development-tools
# Ubuntu Desktop (XFCE4/TigerVNC, first boot of fresh rootfs) THEN the Cursor
# devtools runtime: serialized into one background chain so the two never
# fight over the apt/dpkg lock.
( bash /app/setup-ubuntu-desktop.sh >> /data/ubuntu-desktop/install.log 2>&1; bash /app/setup-devtools-runtime.sh >> /data/development-tools/runtime-setup.log 2>&1 ) &
# Cursor CLI bootstrap (one-shot, persisted on the /data volume)
if [ ! -x /data/cursor-runtime/.local/bin/cursor-agent ]; then
  mkdir -p /data/cursor-runtime
  ( curl -fsS https://cursor.com/install | HOME=/data/cursor-runtime bash ) >/var/log/cursor-install.log 2>&1 || true &
fi

# --- Antigravity CLI (agy) bootstrap on the volume (keeps the image small) ---
if [ ! -x /data/agy-runtime/.local/bin/agy ]; then
  mkdir -p /data/agy-runtime
  ( curl -fsSL https://antigravity.google/cli/install.sh | HOME=/data/agy-runtime bash ) >/var/log/agy-install.log 2>&1 || true &
fi

exec python3 /app/app.py
