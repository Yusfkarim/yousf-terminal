#!/bin/bash
set -eu
# Claude Code on an Ubuntu 24.04 style desktop (DISPLAY :98)
DISPLAY_NUM="${CLAUDE_DISPLAY:-:98}"
export DISPLAY="$DISPLAY_NUM"
export HOME="${CLAUDE_HOME:-/data/claude-desktop}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${CLAUDE_CACHE_HOME:-/tmp/claude-cache}" XDG_DATA_HOME="$HOME/.local/share"
export GTK_THEME=Yaru QT_QPA_PLATFORMTHEME=gtk3
mkdir -p "$HOME/.config/openbox" "$XDG_CACHE_HOME"
cp /usr/local/share/ubuntu-look/menu.xml "$HOME/.config/openbox/menu.xml" 2>/dev/null || true
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
VNC_PORT="${CLAUDE_VNC_PORT:-5920}"
HTTP_PORT="${CLAUDE_DESKTOP_HTTP_PORT:-6098}"
if [ "$(id -u)" = 0 ]; then
  chown -R claudeuser:claudeuser "$HOME" "$XDG_CACHE_HOME"
  as_desktop() { runuser -u claudeuser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" GTK_THEME=Yaru "$@"; }
else
  as_desktop() { "$@"; }
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvfb "$DISPLAY" -screen 0 1440x900x24 -nolisten tcp -ac &
for i in $(seq 1 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_desktop feh --no-fehbg --bg-fill /usr/share/backgrounds/ubuntu24.png &
as_desktop openbox --config-file /usr/local/share/ubuntu-look/openbox-rc.xml &
as_desktop tint2 -c /etc/xdg/tint2/tint2rc &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5988 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport "$VNC_PORT" &
# Ubuntu 24 desktop opens on an xterm running Claude Code (official Linux desktop does not exist)
as_desktop xterm -fa 'Monospace' -fs 12 -T 'Claude Code' -geometry 132x38+60+40 -e bash -lc 'claude; exec bash' &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${HTTP_PORT}" 127.0.0.1:5988 &
wait
exit 0
