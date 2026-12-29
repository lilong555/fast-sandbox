#!/usr/bin/env bash
set -euo pipefail
[[ -s "$RUNNER_TEMP/cold-work/env" ]] || exit 1
source "$RUNNER_TEMP/cold-work/env"
unset GH_TOKEN GITHUB_TOKEN
export E2B_CONNECTION_RETRIES=0
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK" "$SHIM_API_KEY" "$SHIM_HMAC_KEY"
do
  echo "::add-mask::$secret"
done
cleanup() {
  set +e
  if [[ -s "$W/adapter.log" ]]; then
    "$W/venv/bin/python" run.py logs | tee "$E/adapter.log"
  fi
  if [[ -s "$KUBECONFIG" ]]; then
    kubectl get pods -A
    kubectl -n opensandbox-dataplane get events --sort-by=.lastTimestamp | grep -Eiv "token|password|secret|auth|api.key|credential" | tail -15 | cut -c1-240
    kubectl -n opensandbox-system exec daemonset/firecracker-runtime -c firecracker-agent -- sh -c 'cat /var/log/fast-sandbox/*' \
      | grep -E 'firecracker agent pull (started|completed)|P2P gateway artifact fetch failed' \
      | sed -E 's/(P2P gateway artifact fetch failed).*/\1/' | tee "$E/runtime.log"
    pod="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o jsonpath='{.items[0].metadata.name}')"
    kubectl -n opensandbox-dataplane exec "$pod" -c fastlet-proxy -- sh -c 'cat /var/log/fast-sandbox/*' \
      | grep -E 'sandbox parked for async image delivery|firecracker artifact delivery (attempt started|completed)|sandbox artifacts delivered|firecracker sandbox created|firecracker sandbox deleted' \
      | tee "$E/fastlet.log"
    kubectl -n opensandbox-system logs deploy/opensandbox-server --timestamps --tail=-1 \
      | grep 'fsb create served:' | tee "$E/server.log"
    "$W/venv/bin/python" run.py clean
  fi
  if [[ -f "$START" && -d "$WORK" ]]; then
    timeout 160 bash "$START" down > "$W/down.log" 2>&1
    echo "TEARDOWN_RC $?"
  fi
}
trap cleanup EXIT
[[ -s "$KUBECONFIG" ]] || exit 1
kubectl get sandboxpool -o custom-columns=NAME:.metadata.name,MAX:.spec.maxSandboxesPerPod
kubectl --namespace opensandbox-dataplane wait --for=condition=Ready pod -l app=sandbox-fastlet --timeout=30s
sudo find /var/lib/fast-sandbox -maxdepth 3 -type d | sed -n "1,50p"
if [[ ! -e "$W/built" ]]; then
  [[ ! -s "$W/template-id" ]] || exit 1
  "$W/venv/bin/python" run.py build
fi
"$W/venv/bin/python" run.py probe
