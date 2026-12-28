#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-latency
pod="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o jsonpath='{.items[0].metadata.name}')"
kubectl -n opensandbox-dataplane get events --field-selector="involvedObject.name=$pod" -o json |jq -c '[.items[]|select(.reason=="Unhealthy")|{count,lastTimestamp,container:.involvedObject.fieldPath,reason,message:(.message|split("HTTP probe failed")|last|.[0:90])}]'|tee "$E/probes-$1.json"
kubectl -n opensandbox-dataplane exec "$pod" -c fastlet-proxy -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |grep -E 'ROUTE_OBSERVE |cannot suspend route for unverified Sandbox|cannot withdraw route during runtime recovery|control watch disconnected|Self-heal Fastlet Proxy routes|reconcile proxy routes' | grep -Eiv 'token|api.key|credential|signature|authorization|password|vault|script|secret' |sort -u |cut -c1-310 |tee "$E/route-$1.log" |tail -16 || true
df -h / /var/lib/fast-sandbox
