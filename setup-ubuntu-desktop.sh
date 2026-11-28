#!/bin/bash
# First-boot installer for the Ubuntu Desktop (XFCE + TigerVNC + noVNC).
# Runs at boot in the background. Heavy packages are NOT baked into the image
# (Fly's 8 GiB uncompressed limit); they are installed into the live rootfs
# once per boot-of-a-fresh-rootfs. /run is wiped on redeploy, which is exactly
# the signal that packages need reinstalling.
set -u
LOG=/data/ubuntu-desktop/install.log
mkdir -p /data/ubuntu-desktop /run
echo "[setup] boot $(date -u '+%Y-%m-%dT%H:%M:%SZ')" >> "$LOG"
if [ -e /run/ubuntu-desktop.installed ]; then
  echo "[setup] XFCE already present (rootfs persists) — skipping" >> "$LOG"
  exit 0
fi
export DEBIAN_FRONTEND=noninteractive
# Wait for any concurrent apt/dpkg worker (locks are POSIX fcntl locks, so
# `flock` can't see them; scan /proc for whoever holds the lock files open).
lock_held() {
  local target="$1" fd
  for fd in /proc/[0-9]*/fd/*; do
    if [ "$(readlink "$fd" 2>/dev/null)" = "$target" ]; then return 0; fi
  done
  return 1
}
for i in $(seq 1 240); do
  if ! lock_held /var/lib/apt/lists/lock && ! lock_held /var/lib/dpkg/lock-frontend && ! lock_held /var/lib/dpkg/lock; then break; fi
  echo "[setup] waiting for apt/dpkg lock ($i) ..."
  sleep 5
done
{
  for attempt in 1 2 3; do
    echo "[setup] apt-get update (attempt $attempt) ..."
    apt-get update && break
    sleep 5
  done
  echo "[setup] apt-get install xfce4 tigervnc ..."
  apt-get install -y --no-install-recommends \
    xfce4 xfce4-goodies dbus-x11 x11-xserver-utils mesa-utils \
    fonts-noto-core fonts-noto-color-emoji \
    tigervnc-standalone-server tigervnc-common tigervnc-tools \
    mousepad xfce4-terminal xarchiver ristretto xfce4-taskmanager btop
  rc=$?
  echo "[setup] apt-get exit=$rc"
  if [ "$rc" -eq 0 ]; then
    # make Google Chrome visible in the XFCE menu too (installed to /data by first boot)
    if [ -f /data/chrome-runtime/usr/share/applications/google-chrome.desktop ]; then
      cp /data/chrome-runtime/usr/share/applications/google-chrome.desktop /usr/share/applications/google-chrome.desktop || true
    fi
    touch /run/ubuntu-desktop.installed
    echo "[setup] DONE — XFCE4 ready (marker /run/ubuntu-desktop.installed)"
  else
    touch /run/ubuntu-desktop.failed
    echo "[setup] FAILED (exit $rc) — see log above"
  fi
# extras need the XFCE/apt pass to have finished (or failed) first — best effort either way
bash /app/ubuntu-desktop-extras.sh >> "$LOG" 2>&1 || echo "[setup] extras failed (non-fatal)" >> "$LOG"
} >> "$LOG" 2>&1
