#!/bin/bash
# Ubuntu Desktop (XFCE4 via TigerVNC) on DISPLAY :2 — port 5922, localhost only.
# noVNC/websockify on 6080 serves the same session to browsers.
set -u
HOME_DIR="${UBUNTU_DESKTOP_HOME:-/data/ubuntu-desktop}"
LOG="$HOME_DIR/desktop.log"
NOVNC="${NOVNC_DIR:-/usr/share/novnc}"
mkdir -p "$HOME_DIR" /tmp/ubuntu-cache
echo "[ubuntu-desktop] start $(date -u '+%Y-%m-%dT%H:%M:%SZ')" >> "$LOG"
# wait for the first-boot installer (fresh rootfs only)
for i in $(seq 1 150); do
  [ -e /run/ubuntu-desktop.installed ] && break
  if [ -e /run/ubuntu-desktop.failed ]; then echo "installer FAILED — see /data/ubuntu-desktop/install.log" >&2; exit 1; fi
  sleep 6
done
[ -e /run/ubuntu-desktop.installed ] || { echo "installer timeout — see /data/ubuntu-desktop/install.log"; exit 1; }
export HOME="$HOME_DIR"
export XDG_CONFIG_HOME="$HOME_DIR/.config" XDG_CACHE_HOME=/tmp/ubuntu-cache XDG_DATA_HOME="$HOME_DIR/.local/share"
export XKL_XMODMAP_DISABLE=1
export DISPLAY=:2
unset SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS
# VNC passwords are limited to 8 chars by the protocol ("Ubuntu2026!" silently
# truncates to "Ubuntu20"), so the card shows the EFFECTIVE password.
if [ ! -s "$HOME_DIR/.vnc_password" ]; then printf 'Ubuntu20' > "$HOME_DIR/.vnc_password"; chmod 600 "$HOME_DIR/.vnc_password"; fi
if [ ! -s "$HOME_DIR/.vnc_passwd" ]; then printf 'Ubuntu20\n' | vncpasswd -f > "$HOME_DIR/.vnc_passwd" 2>>"$LOG" || true; chmod 600 "$HOME_DIR/.vnc_passwd"; fi
mkdir -p "$HOME_DIR/.vnc"
cat > "$HOME_DIR/.vnc/xstartup" <<'XS'
#!/bin/bash
export DISPLAY=:2
unset SESSION_MANAGER
unset DBUS_SESSION_BUS_ADDRESS
export XKL_XMODMAP_DISABLE=1
# belt & braces: US + Kurdish (Arabic-Latin) keymap — fixes Sorani typing from VNC/mobile keyboards
setxkbmap -model pc105 -layout us,iq -variant ,ku_ara -option grp:alt_shift_toggle 2>/dev/null || true
exec dbus-launch --exit-with-session startxfce4
XS
chmod 755 "$HOME_DIR/.vnc/xstartup"
chown -R ubuntuuser:ubuntuuser "$HOME_DIR" /tmp/ubuntu-cache
# clean slate for :2
pkill -TERM -u ubuntuuser 2>/dev/null || true
sleep 1
as_desktop() { runuser -u ubuntuuser -- env HOME="$HOME_DIR" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY=:2 "$@"; }
cleanup() { as_desktop pkill -TERM -u ubuntuuser 2>/dev/null || true; kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_desktop Xvnc :2 -geometry 1920x1080 -depth 24 -localhost yes -rfbport 5922 -SecurityTypes VncAuth -PasswordFile "$HOME_DIR/.vnc_passwd" -AlwaysShared -dpi 96 &
for i in $(seq 1 60); do [ -S /tmp/.X11-unix/X2 ] && break; sleep .5; done
as_desktop bash "$HOME_DIR/.vnc/xstartup" >> "$LOG" 2>&1 &
as_desktop websockify --web "$NOVNC" 127.0.0.1:6080 127.0.0.1:5922 &
( bash /app/ubuntu-set-wallpaper.sh >> "$LOG" 2>&1 || true ) &
wait
exit 0
