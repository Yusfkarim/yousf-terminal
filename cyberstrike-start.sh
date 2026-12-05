#!/bin/bash
set -eu
# CyberStrike (open-source CLI/TUI) on an Ubuntu 24.04 style desktop (DISPLAY :92)
# The GitHub release is the terminal app; the website's GUI desktop is
# sign-in gated, so the desktop opens an xterm window running the official CLI.
export DISPLAY="${CYBERSTRIKE_DISPLAY:-:92}"
export HOME="${CYBERSTRIKE_HOME:-/data/cyberstrike}"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="${CYBERSTRIKE_CACHE_HOME:-$HOME/.cache}" XDG_DATA_HOME="$HOME/.local/share"
export GTK_THEME=Yaru QT_QPA_PLATFORMTHEME=gtk3
mkdir -p "$HOME/.config/openbox" "$XDG_CACHE_HOME"
cp /usr/local/share/ubuntu-look/menu.xml "$HOME/.config/openbox/menu.xml" 2>/dev/null || true
IDE="${CYBERSTRIKE_DESKTOP_BIN:-/data/development-tools/opt/cyberstrike/cyberstrike}"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
# The binary lands on the /data volume via a first-boot install (see
# setup-cyberstrike.sh); wait for it before launching the window manager.
for i in $(seq 1 180); do [ -x "$IDE" ] && break; sleep 1; done
if [ ! -x "$IDE" ]; then
  echo "[cyberstrike] binary not found at $IDE (first-boot install still running or failed)" >&2
  exit 1
fi
if [ "$(id -u)" = 0 ]; then
  chown -R cyberstrikeuser:cyberstrikeuser "$HOME" "$XDG_CACHE_HOME"
  as_desktop() { runuser -u cyberstrikeuser -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" GTK_THEME=Yaru "$@"; }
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
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport 5992 &
as_desktop x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport 5905 &
# Ubuntu 24 desktop opens on an xterm running CyberStrike (the GUI desktop
# build is sign-in gated; the CLI is the open-source product)
as_desktop xterm -fa 'Monospace' -fs 13 -T 'CyberStrike' -geometry 140x40+60+40 -e bash -lc "$IDE; exec bash" &
as_desktop websockify --web "$NOVNC" "127.0.0.1:${CYBERSTRIKE_DESKTOP_HTTP_PORT:-6092}" 127.0.0.1:5992 &
wait
exit 0
