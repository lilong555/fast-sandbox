#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-handoff && test -f "$W/ready"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
source "$START"
TEMPLATE_ID="$(cat "$WORK/template-id")"
ACTION="warm-preheat"
dart_metrics_summary |tee "$E/preheat-nodes.txt"
for pod in $(runtime_pods);do
  n=$(kubectl -n "$NS" get pod "$pod" -o 'jsonpath={.spec.nodeName}')
  kubectl -n "$NS" exec "$pod" -c firecracker-agent -- sh -c 'curl -fsS --noproxy "*" "http://127.0.0.1:8147/metrics"' 2>/dev/null |grep -E '^dart_[a-zA-Z0-9_]+([ {])'|grep -Eiv 'url=|key=|secret|token|user|bearer|bucket|object=|target=|host=|path=|file='|head -130 >"$E/$n-counts.log" || true
  kubectl -n "$NS" exec "$pod" -c firecracker-agent -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |grep -E 'agent pull (completed|started)|retrying.*pull|pull failed'|grep -Eiv 'key=|secret|token|password|authorization|bearer|https?://'|tail -18 |cut -c1-200 || true
done
(p2p_evidence "warm preheat") 2>&1 |tee "$E/preheat.txt"
