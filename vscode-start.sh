#!/bin/bash
set -eu
export ANDROID_HOME=/data/development-tools/android-sdk
export JAVA_HOME=/data/development-tools/opt/android-studio/jbr
export PATH=/data/development-tools/opt/flutter/bin:$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH
export DISPLAY="${VSCODE_DISPLAY:-:90}"
export HOME="${VSCODE_HOME:-/data/vscode-desktop}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${VSCODE_CACHE_HOME:-$HOME/.cache}" XDG_DATA_HOME="$HOME/.local/share"
export CHROME_EXECUTABLE=/usr/bin/chromium
export GRADLE_USER_HOME="$HOME/.gradle" PUB_CACHE="$HOME/.pub-cache"
export TMPDIR="$HOME/.tmp"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$TMPDIR"
IDE="${VSCODE_DESKTOP_BIN:-/data/development-tools/opt/vscode/code}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
if [ "$(id -u)" = 0 ]; then
  chown -R codeuser:codeuser "$HOME" "$XDG_CACHE_HOME"
  bash /app/fix-browser-routing.sh codeuser "$HOME" vscode
  as_desktop() { runuser -u codeuser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" "$@"; }
else
  as_desktop() { "$@"; }
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop openbox &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5990 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5904 &
as_desktop "$IDE" --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir="$HOME/.config/Code" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${VSCODE_DESKTOP_HTTP_PORT:-6090}" 127.0.0.1:5990 &
wait
exit 0
