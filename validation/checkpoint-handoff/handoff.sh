#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-handoff && test -f "$W/ready"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
bash diagnostics.sh summary
rc=0
python3 -c "import rounds, handoff; assert callable(rounds.reachable)"
python3 -u handoff.py || rc=$?
bash diagnostics.sh summary
for p in $(kubectl -n opensandbox-system get pods -o name|grep 'firecracker-runtime-');do
  n=$(kubectl -n opensandbox-system get "$p" -o jsonpath='{.spec.nodeName}')
  kubectl -n opensandbox-system exec "$p" -c firecracker-agent -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |grep -E 'firecracker agent checkpoint pull (started|completed)' |grep -Eiv 'access.key|secret|bearer|password|token|credential|authorization' |cut -c1-260 |tee "$E/$n.log" || true
done
exit "$rc"
