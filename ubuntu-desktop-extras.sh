#!/bin/bash
# Ubuntu Desktop extras (idempotent, safe to re-run):
#   1) passwordless sudo for ubuntuuser (full root power in the terminal)
#   2) bash aliases so `apt`/`dpkg`/... act as root directly
#   3) Microsoft Edge (stable, pinned, /data/edge-runtime) + symlink
#   4) desktop icons on the XFCE desktop (Chrome, Edge, OpenCode, Root Terminal)
#   5) wallpaper file copied into place (set live by ubuntu-set-wallpaper.sh)
set -u
HOME_DIR=/data/ubuntu-desktop
LOG="$HOME_DIR/extras.log"
mkdir -p "$HOME_DIR" /run
echo "[extras] run $(date -u '+%Y-%m-%dT%H:%M:%SZ')" >> "$LOG"
{
set -x
# --- 1) full root for ubuntuuser -------------------------------------------
if ! command -v sudo >/dev/null; then
  lock_held() {
    local target="$1" fd
    for fd in /proc/[0-9]*/fd/*; do
      if [ "$(readlink "$fd" 2>/dev/null)" = "$target" ]; then return 0; fi
    done
    return 1
  }
  for i in $(seq 1 180); do
    if ! lock_held /var/lib/apt/lists/lock && ! lock_held /var/lib/dpkg/lock-frontend && ! lock_held /var/lib/dpkg/lock; then break; fi
    echo "[extras] waiting for apt/dpkg lock ($i) ..."
    sleep 5
  done
  apt-get update -qq || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends sudo || echo "[extras] sudo install FAILED"
fi
if command -v sudo >/dev/null; then
  printf 'ubuntuuser ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/90-ubuntu-desktop
  chmod 440 /etc/sudoers.d/90-ubuntu-desktop
  echo "[extras] sudoers: ubuntuuser NOPASSWD"
fi

# --- 2) bash aliases: type `apt update`, get root --------------------------
ALIAS_MARK="# ubuntu-desktop root aliases"
touch "$HOME_DIR/.bashrc"
if ! grep -qF "$ALIAS_MARK" "$HOME_DIR/.bashrc"; then
  cat >> "$HOME_DIR/.bashrc" <<'EOF'

# ubuntu-desktop root aliases
alias apt='sudo apt'
alias apt-get='sudo apt-get'
alias dpkg='sudo dpkg'
alias systemctl='sudo systemctl'
alias service='sudo service'
alias update='sudo apt update'
alias upgrade='sudo apt upgrade'
alias install='sudo apt install'
alias root='sudo -i'
EOF
  echo "[extras] bash aliases written"
fi

# --- 3) Microsoft Edge (stable) ---------------------------------------------
EDGE_VER="143.0.3650.80-1"
EDGE_URL="https://packages.microsoft.com/repos/edge/pool/main/m/microsoft-edge-stable/microsoft-edge-stable_${EDGE_VER}_amd64.deb"
EDGE_SHA="528877731d82c3b01fe1f3622b7b0fdefa69a633f4bc7b8c1582bc9e07d08f00"
if ! find /data/edge-runtime -name msedge -type f -perm -u+x 2>/dev/null | grep -q .; then
  mkdir -p /data/edge-runtime
  if curl -fL --retry 3 --retry-all-errors -o /data/edge.deb "$EDGE_URL" \
     && echo "$EDGE_SHA  /data/edge.deb" | sha256sum -c - \
     && dpkg-deb -x /data/edge.deb /data/edge-runtime \
     && rm -f /data/edge.deb && chmod -R a+rX /data/edge-runtime; then
    echo "[extras] edge installed to /data/edge-runtime"
  else
    echo "[extras] EDGE INSTALL FAILED"; rm -f /data/edge.deb
  fi
else
  echo "[extras] edge already present"
fi
EDGE_BIN="$(find /data/edge-runtime -name msedge -type f -perm -u+x 2>/dev/null | head -1)"
if [ -n "$EDGE_BIN" ]; then ln -sf "$EDGE_BIN" /usr/local/bin/microsoft-edge; fi
EDGE_ICON="$(find /data/edge-runtime -name 'product_logo_256.png' 2>/dev/null | head -1)"
[ -z "$EDGE_ICON" ] && EDGE_ICON="$EDGE_BIN"

# --- menu entries (Chrome, Edge) --------------------------------------------
mkdir -p /usr/share/applications
if [ -f /data/chrome-runtime/usr/share/applications/google-chrome.desktop ]; then
  cp /data/chrome-runtime/usr/share/applications/google-chrome.desktop /usr/share/applications/google-chrome.desktop || true
fi
cat > /usr/share/applications/microsoft-edge.desktop <<EOF
[Desktop Entry]
Version=1.0
Name=Microsoft Edge
Comment=Browse the web
Exec=/usr/local/bin/microsoft-edge --no-sandbox --disable-gpu --disable-dev-shm-usage %U
Icon=${EDGE_ICON}
Terminal=false
Type=Application
Categories=Network;WebBrowser;
MimeType=text/html;text/xml;application/xhtml+xml;
StartupWMClass=microsoft-edge
EOF

# --- 4) desktop icons ---------------------------------------------------------
DD="$HOME_DIR/Desktop"
mkdir -p "$DD"
CHROME_ICON=/data/chrome-runtime/opt/google/chrome/product_logo_256.png
OC_ICON=/data/opencode-runtime/usr/share/icons/hicolor/128x128/apps/ai.opencode.png
TERM_ICON=/usr/share/icons/hicolor/128x128/apps/org.xfce.terminal.png
[ -f "$TERM_ICON" ] || TERM_ICON=org.xfce.terminal
cat > "$DD/Google Chrome.desktop" <<EOF
[Desktop Entry]
Version=1.0
Name=Google Chrome
Comment=Browse the web
Exec=/usr/bin/google-chrome --no-sandbox --disable-gpu --disable-dev-shm-usage %U
Icon=${CHROME_ICON}
Terminal=false
Type=Application
Categories=Network;WebBrowser;
StartupWMClass=google-chrome
EOF
cat > "$DD/Microsoft Edge.desktop" <<EOF
[Desktop Entry]
Version=1.0
Name=Microsoft Edge
Comment=Browse the web
Exec=/usr/local/bin/microsoft-edge --no-sandbox --disable-gpu --disable-dev-shm-usage %U
Icon=${EDGE_ICON}
Terminal=false
Type=Application
Categories=Network;WebBrowser;
StartupWMClass=microsoft-edge
EOF
cat > "$DD/OpenCode Desktop.desktop" <<EOF
[Desktop Entry]
Version=1.0
Name=OpenCode Desktop
Comment=Open source AI coding agent
Exec=/usr/local/bin/opencode-desktop --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir=/data/ubuntu-desktop/.config/opencode-desktop
Icon=${OC_ICON}
Terminal=false
Type=Application
Categories=Development;
StartupWMClass=ai.opencode.desktop
EOF
cat > "$DD/Root Terminal.desktop" <<EOF
[Desktop Entry]
Version=1.0
Name=Root Terminal
Comment=Full root shell (sudo -i)
Exec=xfce4-terminal --command="sudo -i" --title="Root Terminal"
Icon=${TERM_ICON}
Terminal=false
Type=Application
Categories=System;TerminalEmulator;
StartupWMClass=xfce4-terminal
EOF
chmod 755 "$DD"/*.desktop
echo "[extras] desktop icons written:"; ls -la "$DD"

# --- 5) wallpaper -------------------------------------------------------------
if [ -f /app/assets/ubuntu-wallpaper.jpg ]; then
  cp /app/assets/ubuntu-wallpaper.jpg "$HOME_DIR/wallpaper.jpg"
  chmod 644 "$HOME_DIR/wallpaper.jpg"
  echo "[extras] wallpaper copied from /app/assets"
fi
chown -R ubuntuuser:ubuntuuser "$HOME_DIR"
# apply live if the XFCE session is already up (no-op otherwise)
if [ -S /tmp/.X11-unix/X2 ]; then
  bash /app/ubuntu-set-wallpaper.sh || echo "[extras] wallpaper set deferred to desktop start"
fi
} >> "$LOG" 2>&1
echo "[extras] done — see $LOG"
