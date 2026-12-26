#!/bin/bash
set -euo pipefail
cli=$(command -v cubemastercli || sudo find /usr/local/services -name cubemastercli -type f -print -quit)
test -x "$cli"
export CUBE_PROXY_NODE_IP=127.0.0.1 CUBE_PROXY_PORT_HTTP=80 CUBE_PROXY_SCHEME=http CUBE_SANDBOX_DOMAIN=cube.app
export CUBE_API_URL=http://127.0.0.1:3000
export CUBE_API_KEY=e2b_000000
for attempt in {1..30}; do
  if sudo "$cli" tpl create-from-image --image cube-sandbox-int.tencentcloudcr.com/cube-sandbox/sandbox-code:latest --writable-layer-size 1G --expose-port 49999 --expose-port 49983 --probe 49999 2>&1 | tee "$RUNNER_TEMP/create.log"; then
    break
  fi
  grep -Fq "no healthy nodes available for template creation" "$RUNNER_TEMP/create.log" || exit 1
  if grep -q 'job_id:' "$RUNNER_TEMP/create.log"; then exit 1; fi
  if (( attempt == 1 || attempt % 6 == 0 )); then
    sudo cubeopscli --address 127.0.0.1 --port 3010 node list || true
  fi
  sleep 4
done
job=$(sed -nE 's/.*job_id: +([a-z0-9-]+).*/\1/p' "$RUNNER_TEMP/create.log" | head -1)
test -n "$job"
for i in {1..135}; do
  sudo "$cli" tpl status --job-id "$job" > "$RUNNER_TEMP/build.log" 2>&1 || {
    head -20 "$RUNNER_TEMP/build.log"
    exit 1
  }
  grep -Ei 'status:|progress:|phase:' "$RUNNER_TEMP/build.log" | head -4
  if grep -Eq '(template_status|status): +READY' "$RUNNER_TEMP/build.log"; then break; fi
  if grep -Eiq '(status|phase): +FAILED' "$RUNNER_TEMP/build.log"; then
    tail -20 "$RUNNER_TEMP/build.log"
    exit 1
  fi
  sleep 4
done
grep -Eq '(template_status|status): +READY' "$RUNNER_TEMP/build.log"
CUBE_TEMPLATE_ID=$(sed -nE 's/.*template_id: +([a-z0-9-]+).*/\1/p' "$RUNNER_TEMP/build.log" | head -1)
export CUBE_TEMPLATE_ID
test -n "$CUBE_TEMPLATE_ID"
echo "ready template $CUBE_TEMPLATE_ID"
python3 smoke.py
