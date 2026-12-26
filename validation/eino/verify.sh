#!/bin/bash
set -euo pipefail
cli=$(command -v cubemastercli || sudo find /usr/local/services -name cubemastercli -type f -print -quit)
test -x "$cli"
export CUBE_PROXY_NODE_IP=127.0.0.1 CUBE_PROXY_PORT_HTTP=80 CUBE_PROXY_SCHEME=http CUBE_SANDBOX_DOMAIN=cube.app
export CUBE_API_URL=http://127.0.0.1:3000

for attempt in {1..30}; do
  if sudo "$cli" tpl create-from-image --image cube-sandbox-int.tencentcloudcr.com/cube-sandbox/sandbox-code:latest --writable-layer-size 1G --expose-port 49999 --expose-port 49983 --probe 49999 2>&1 | tee "$RUNNER_TEMP/create.log"; then
    break
  fi
  grep -Fq "no healthy nodes available for template creation" "$RUNNER_TEMP/create.log" || exit 1
  if grep -Eq 'job_id[:=]' "$RUNNER_TEMP/create.log"; then exit 1; fi
  if (( attempt == 1 || attempt % 6 == 0 )); then
    sudo cubeopscli --address 127.0.0.1 --port 3010 node list || true
  fi
  sleep 4
done
grep -q 'template image job succeeded' "$RUNNER_TEMP/create.log"
CUBE_TEMPLATE_ID=$(sed -nE 's/.*template image job succeeded template_id=([a-z0-9-]+).*/\1/p' "$RUNNER_TEMP/create.log")
export CUBE_TEMPLATE_ID
test -n "$CUBE_TEMPLATE_ID"
echo "ready template $CUBE_TEMPLATE_ID"
python3 smoke.py
