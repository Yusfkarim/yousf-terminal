#!/bin/bash
set -eu
# OpenCode Desktop on an Ubuntu 24.04 style desktop (DISPLAY :99)
DISPLAY_NUM="${OPENCODE_DISPLAY:-:99}"
export DISPLAY="$DISPLAY_NUM"
export HOME="${OPENCODE_HOME:-/data/opencode-desktop}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${OPENCODE_CACHE_HOME:-/tmp/opencode-cache}" XDG_DATA_HOME="$HOME/.local/share"
export GTK_THEME=Yaru QT_QPA_PLATFORMTHEME=gtk3
mkdir -p "$HOME/.config/openbox" "$XDG_CACHE_HOME"
cp /usr/local/share/ubuntu-look/menu.xml "$HOME/.config/openbox/menu.xml" 2>/dev/null || true
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
VNC_PORT="${OPENCODE_VNC_PORT:-5921}"
HTTP_PORT="${OPENCODE_DESKTOP_HTTP_PORT:-6099}"
OCD="${OPENCODE_DESKTOP_BIN:-/opt/OpenCode/ai.opencode}"
[ ! -x "$OCD" ] && OCD=/data/opencode-runtime/opt/OpenCode/ai.opencode
if [ "$(id -u)" = 0 ]; then
  chown -R opencodeuser:opencodeuser "$HOME" "$XDG_CACHE_HOME"
  as_desktop() { runuser -u opencodeuser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" GTK_THEME=Yaru "$@"; }
else
  as_desktop() { "$@"; }
fi
# Ensure the local FreeLLMAPI gateway for slot 1 is up so the configured
# "freellmapi" provider in opencode.json is reachable on 127.0.0.1:13101.
if [ "$(id -u)" = 0 ] && [ -f /app/freellm_router.py ]; then
  ( python3 -c "import sys; sys.path.insert(0,'/app'); import freellm_router; freellm_router.start(1)" >/dev/null 2>&1 || true ) &
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1440x900x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop feh --no-fehbg --bg-fill /usr/share/backgrounds/ubuntu24.png &
as_desktop openbox --config-file /usr/local/share/ubuntu-look/openbox-rc.xml &
as_desktop tint2 -c /etc/xdg/tint2/tint2rc &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5989 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport "$VNC_PORT" &
if [ -x "$OCD" ]; then
  as_desktop "$OCD" --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir="$HOME/.config/opencode-desktop" &
else
  as_desktop xterm -fa 'Monospace' -fs 12 -T 'OpenCode' -e bash -lc 'opencode; exec bash' &
fi
as_desktop websockify --web "$NOVNC" "127.0.0.1:${HTTP_PORT}" 127.0.0.1:5989 &
wait
exit 0
