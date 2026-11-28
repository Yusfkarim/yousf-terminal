#!/bin/bash
set -eu
export DISPLAY="${DEVIN_DISPLAY:-:89}"
export HOME="${DEVIN_HOME:-/data/devin-desktop}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${DEVIN_CACHE_HOME:-/tmp/devin-cache}" XDG_DATA_HOME="$HOME/.local/share"
export XDG_RUNTIME_DIR="${DEVIN_RUNTIME_DIR:-/tmp/devin-runtime}"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$XDG_RUNTIME_DIR" /tmp/devin-extra
chmod 700 "$HOME" "$XDG_RUNTIME_DIR"
IDE="${DEVIN_DESKTOP_BIN:-/usr/share/devin-desktop/devin-desktop}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
if [ "$(id -u)" = 0 ]; then
  chown devinuser:devinuser "$HOME" "$XDG_CACHE_HOME" "$XDG_RUNTIME_DIR" /tmp/devin-extra
  chown devinuser:devinuser "$HOME/.vnc_password"
  as_desktop() { runuser -u devinuser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" DISPLAY="$DISPLAY" "$@"; }
else
  as_desktop() { "$@"; }
fi
as_desktop mkdir -p "$XDG_CONFIG_HOME"
# Do not route OAuth links into ChatGPT Desktop: this user needs an actual
# browser for HTTP(S), and Devin must receive its own deep-link callbacks.
as_desktop xdg-mime default devin-login-browser.desktop x-scheme-handler/http x-scheme-handler/https text/html
as_desktop xdg-mime default devin-desktop.UrlHandler.desktop x-scheme-handler/devin x-scheme-handler/windsurf
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop openbox &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5989 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5903 &
as_desktop dbus-run-session -- "$IDE" --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir="$HOME/.config/devin-desktop" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${DEVIN_DESKTOP_HTTP_PORT:-6089}" 127.0.0.1:5989 &
wait
exit 0
