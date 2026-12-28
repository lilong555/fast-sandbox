#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-latency
pod="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o jsonpath='{.items[0].metadata.name}')"
kubectl -n opensandbox-dataplane get events --field-selector="involvedObject.name=$pod" -o json |jq -c '[.items[]|select(.reason=="Unhealthy")|{count,lastTimestamp,container:.involvedObject.fieldPath,reason,message:(.message|split("HTTP probe failed")|last|.[0:90])}]'|tee "$E/probes-$1.json"
kubectl -n opensandbox-dataplane exec "$pod" -c fastlet-proxy -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |grep -iE 'recovery|reconcil|not ready|availability|[Uu]navailable|deadline exceeded|[Tt]imeout|[Ff]ail|re-ready'|grep -Eiv 'secret|password|token|header|auth|credential|argv|vault|env=|http:|https:|access.key|key=' |tail -25 |cut -c1-230 |tee "$E/signals-$1.log" || true
df -h / /var/lib/fast-sandbox
