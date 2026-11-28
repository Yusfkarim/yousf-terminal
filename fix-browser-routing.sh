#!/bin/bash
set -eu
user="$1"; home="$2"; app="$3"
apps="$home/.local/share/applications"
mkdir -p "$apps" "$home/.config"
cat > "$apps/dev-browser.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Development Browser
Exec=/usr/bin/chromium --no-sandbox --disable-dev-shm-usage %U
Terminal=false
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;
Categories=Network;WebBrowser;
EOF
if [ "$app" = vscode ]; then
cat > "$apps/dev-vscode-uri.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=VS Code URL Handler
Exec=/data/development-tools/opt/vscode/bin/code --no-sandbox --user-data-dir=$home/.config/Code --open-url %U
Terminal=false
MimeType=x-scheme-handler/vscode;
NoDisplay=true
EOF
fi
chown -R "$user:$user" "$apps"
runuser -u "$user" -- env HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" xdg-mime default dev-browser.desktop x-scheme-handler/http x-scheme-handler/https text/html
if [ "$app" = vscode ]; then
 runuser -u "$user" -- env HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" xdg-mime default dev-vscode-uri.desktop x-scheme-handler/vscode
fi
