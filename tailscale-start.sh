#!/bin/bash
set -u
mkdir -p /data/tailscale /run/tailscale
chmod 700 /data/tailscale
/usr/local/bin/tailscaled --tun=userspace-networking --state=/data/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock &
for n in $(seq 1 50); do [ -S /run/tailscale/tailscaled.sock ] && break; sleep .2; done
/usr/local/bin/tailscale --socket=/run/tailscale/tailscaled.sock up --hostname="${FLY_APP_NAME:-yusf-antigravity}" --accept-dns=false --timeout=5m >/data/tailscale-login.log 2>&1 || true
wait
