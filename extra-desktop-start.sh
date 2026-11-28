#!/bin/bash
set -eu
n="$1"
case "$n" in
12) slug=deepai; exe='/data/extra-ides/opt/deepai/opt/DeepAI Code/deepai-code'; scheme='deepai-code';;
13) slug=qoder; exe='/data/extra-ides/opt/qoder/usr/share/qoder/qoder'; scheme='qoder-ide;qoder';;
14) slug=ohmypi; exe='/data/extra-ides/opt/omp'; scheme='';;
15) slug=orca; exe='/data/extra-ides/opt/orca/opt/Orca/orca-ide'; scheme='orca';;
16) slug=qwencoder; exe='/usr/bin/chromium'; scheme='';;
17) slug=goose; exe='/data/extra-ides/opt/goose/usr/lib/goose/Goose'; scheme='goose';;
*) exit 2;;
esac
user="ide$n"
# The per-slot user is normally baked into the image; create it here too so a
# rebuilt image can never make a desktop fail to start.
if ! id -u "$user" >/dev/null 2>&1; then
  groupadd -g "$((1088+n))" "$user" 2>/dev/null || true
  useradd -u "$((1088+n))" -g "$((1088+n))" -M -s /bin/bash "$user" 2>/dev/null || true
fi
export HOME="/data/extra-desktops/$slug" DISPLAY=":$((80+n))"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share"
export TMPDIR="$HOME/.tmp" GRADLE_USER_HOME="$HOME/.gradle" PUB_CACHE="$HOME/.pub-cache"
export ANDROID_HOME=/data/development-tools/android-sdk JAVA_HOME=/data/development-tools/opt/android-studio/jbr CHROME_EXECUTABLE=/usr/bin/chromium
export PATH="/data/development-tools/opt/flutter/bin:$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME/applications" "$TMPDIR"
chown -R "$user:$user" "$HOME"
as_user() { runuser -u "$user" -- env HOME="$HOME" XDG_CONFIG_HOME="$XDG_CONFIG_HOME" XDG_CACHE_HOME="$XDG_CACHE_HOME" XDG_DATA_HOME="$XDG_DATA_HOME" DISPLAY="$DISPLAY" TMPDIR="$TMPDIR" "$@"; }
bash /app/fix-browser-routing.sh "$user" "$HOME" other
if [ -n "$scheme" ]; then
 file="$XDG_DATA_HOME/applications/extra-uri.desktop"
 case "$n" in
  13) suffix="--open-url %U";;
  *) suffix="%U";;
 esac
 printf '[Desktop Entry]\nType=Application\nName=%s URI Handler\nExec="%s" --no-sandbox --disable-dev-shm-usage %s\nTerminal=false\nNoDisplay=true\nMimeType=' "$slug" "$exe" "$suffix" > "$file"
 IFS=';' read -ra schemes <<< "$scheme"; for s in "${schemes[@]}"; do printf 'x-scheme-handler/%s;' "$s" >> "$file"; done; printf '\n' >> "$file"; chown "$user:$user" "$file"
 for s in "${schemes[@]}"; do as_user xdg-mime default extra-uri.desktop "x-scheme-handler/$s"; done
fi
cleanup() { kill $(jobs -p) 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT TERM INT
as_user Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -ac &
for i in $(seq 1 80); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep .1; done
as_user openbox &
as_user x11vnc -display "$DISPLAY" -localhost -no6 -nopw -forever -shared -rfbport "$((5980+n))" &
as_user x11vnc -display "$DISPLAY" -localhost -no6 -passwdfile "$HOME/.vnc_password" -forever -shared -rfbport "$((5900+n))" &
as_user websockify --web /usr/share/novnc "127.0.0.1:$((6080+n))" "127.0.0.1:$((5980+n))" &
case "$n" in
14) as_user xterm -fa monospace -fs 13 -geometry 110x35 -e "$exe" & ;;
16) as_user "$exe" --no-sandbox --disable-dev-shm-usage --app=https://coder.qwen.ai/ & ;;
*) as_user "$exe" --no-sandbox --disable-gpu --disable-dev-shm-usage & ;;
esac
wait
exit 0
