#!/bin/bash
set -eu
export DEBIAN_FRONTEND=noninteractive
if command -v clang++ >/dev/null && command -v xterm >/dev/null && pkg-config --exists gtk+-3.0; then exit 0; fi
apt-get update -qq
apt-get install -y -qq --no-install-recommends clang cmake ninja-build pkg-config libgtk-3-dev liblzma-dev mesa-utils xterm
