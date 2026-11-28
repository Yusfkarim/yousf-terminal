#!/bin/bash
# DeepSeek Harness web UI. Node 24 and the package live on the persistent volume.
export PATH=/data/node24/bin:$PATH
export HOME=/data/deepseek-harness/home
export DSH_HOME=/data/deepseek-harness/home/.dsh
mkdir -p "$HOME" /data/deepseek-harness/logs
cd /data/deepseek-harness
exec /data/node24/bin/node /data/dsh-npm/node_modules/@deepseek-ai/dsh/lib/bin.js \
  --profile web --port 3080 --host 127.0.0.1 --no-open \
  --trusted-host yusf.fly.dev \
  --trusted-host yusf.fly.dev:443 \
  --trusted-host 127.0.0.1:3080 \
  --trusted-host localhost:3080
