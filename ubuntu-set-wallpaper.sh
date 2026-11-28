#!/bin/bash
# Set the XFCE wallpaper for the Ubuntu Desktop session (DISPLAY :2) as ubuntuuser.
# Called from ubuntu-desktop-start.sh (after the panel comes up) and from the
# extras installer. Idempotent.
set -u
WP="${1:-/data/ubuntu-desktop/wallpaper.jpg}"
[ -f "$WP" ] || { echo "[wallpaper] missing $WP"; exit 1; }
for i in $(seq 1 30); do
  XPID=$(pgrep -u ubuntuuser -f 'xfce4-session' | head -1)
  [ -n "$XPID" ] && kill -0 "$XPID" 2>/dev/null && break
  sleep 2
done
DBUS=""
[ -n "$XPID" ] && DBUS=$(tr '\0' '\n' < "/proc/$XPID/environ" 2>/dev/null | sed -n 's/^DBUS_SESSION_BUS_ADDRESS=//p')
runuser -u ubuntuuser -- env HOME=/data/ubuntu-desktop XDG_CONFIG_HOME=/data/ubuntu-desktop/.config \
  DISPLAY=:2 ${DBUS:+DBUS_SESSION_BUS_ADDRESS="$DBUS"} bash -c '
    ok=0
    for p in $(xfconf-query -c xfce4-desktop -l 2>/dev/null | grep "last-image"); do
      xfconf-query -c xfce4-desktop -p "$p" -s "'"$WP"'" && ok=1
    done
    # fallback: if no monitor properties exist yet, create the standard one
    if [ "$ok" = "0" ] && ! xfconf-query -c xfce4-desktop -l 2>/dev/null | grep -q "last-image"; then
      xfconf-query -c xfce4-desktop -n -p /backdrop/screen0/monitor0/workspace0/last-image -t string -s "'"$WP"'" && ok=1
    fi
    xfdesktop --reload 2>/dev/null || true
    echo "[wallpaper] done ok=$ok"'
