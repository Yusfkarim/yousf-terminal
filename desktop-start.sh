#!/bin/bash
set -eu
export DISPLAY="${DESKTOP_DISPLAY:-:86}"
export HOME="${DESKTOP_HOME:-/data/antigravity}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share"
mkdir -p "$HOME"
IDE="${ANTIGRAVITY_IDE:-/opt/antigravity/antigravity-ide}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
if [ "$(id -u)" = 0 ]; then
  chown -R desktop:desktop "$HOME"
  as_desktop() { runuser -u desktop -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" "$@"; }
else
  as_desktop() { "$@"; }
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop openbox &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5986 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5900 &
as_desktop "$IDE" --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir="$HOME/.config/antigravity-ide" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${DESKTOP_HTTP_PORT:-6086}" 127.0.0.1:5986 &
wait
exit 0
