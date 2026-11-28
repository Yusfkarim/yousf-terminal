#!/bin/bash
set -eu
export ANDROID_HOME=/data/development-tools/android-sdk
export JAVA_HOME=/data/development-tools/opt/android-studio/jbr
export PATH=/data/development-tools/opt/flutter/bin:$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH
export DISPLAY="${ANDROID_DISPLAY:-:91}"
export HOME="${ANDROID_DESKTOP_HOME:-/data/android-desktop}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${ANDROID_CACHE_HOME:-$HOME/.cache}" XDG_DATA_HOME="$HOME/.local/share"
export CHROME_EXECUTABLE=/usr/bin/chromium
export GRADLE_USER_HOME="$HOME/.gradle" PUB_CACHE="$HOME/.pub-cache"
export TMPDIR="$HOME/.tmp"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$TMPDIR"
IDE="${ANDROID_DESKTOP_BIN:-/data/development-tools/opt/android-studio/bin/studio.sh}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
if [ "$(id -u)" = 0 ]; then
  chown -R androiduser:androiduser "$HOME" "$XDG_CACHE_HOME"
  bash /app/fix-browser-routing.sh androiduser "$HOME" android
  as_desktop() { runuser -u androiduser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" "$@"; }
else
  as_desktop() { "$@"; }
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop openbox &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5991 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5905 &
as_desktop "$IDE" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${ANDROID_DESKTOP_HTTP_PORT:-6091}" 127.0.0.1:5991 &
wait
exit 0
