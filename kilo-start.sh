#!/bin/bash
set -eu
export DISPLAY="${KILO_DISPLAY:-:87}"
export HOME="${KILO_HOME:-/data/kilo}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${KILO_CACHE_HOME:-/tmp/kilo-cache}" XDG_DATA_HOME="$HOME/.local/share"
mkdir -p "$HOME" "$XDG_CACHE_HOME"
IDE="${KILO_DESKTOP_BIN:-/usr/lib/kilo-desktop/kilo-desktop}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
if [ "$(id -u)" = 0 ]; then
  chown -R kilouser:kilouser "$HOME" "$XDG_CACHE_HOME"
  as_desktop() { runuser -u kilouser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" "$@"; }
else
  as_desktop() { "$@"; }
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop openbox &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5987 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5901 &
as_desktop "$IDE" --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir="$HOME/.config/kilo-desktop" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${KILO_DESKTOP_HTTP_PORT:-6087}" 127.0.0.1:5987 &
wait
exit 0
