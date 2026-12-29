#!/usr/bin/env bash
set +e
[[ -s "$RUNNER_TEMP/round/env" ]] || exit 0
source "$RUNNER_TEMP/round/env"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
if [[ -s "$KUBECONFIG" ]];then
  kubectl get pods -A -o wide |tail -36
  kubectl -n opensandbox-dataplane get events --sort-by=.lastTimestamp | tail -14|grep -Eiv 'secret|authorization|credential|token|api.key'|cut -c1-220
  kubectl -n opensandbox-dataplane get sandboxtemplate -o json|jq -r '.items[]|.status.phase,.status.message' |grep -Eiv 'secret|authorization|credential|token|api.key'|cut -c1-250
  kubectl -n opensandbox-system exec daemonset/firecracker-runtime -c firecracker-agent -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |grep -E 'firecracker agent pull (started|completed)|runtime-agent publish completed' |grep -Eiv 'secret|authorization|credential|token|api.key'|tee "$E/runtime.log"|tail -20
  pod="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o jsonpath='{.items[0].metadata.name}')"
  kubectl -n opensandbox-dataplane exec "$pod" -c fastlet-proxy -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null|grep -E 'firecracker sandbox (created|deleted)|firecracker snapshot |snapshot (completed|succeeded|failed)|fastlet create timing|releas.*paused|pause window' |grep -Eiv 'secret|authorization|credential|token|api.key|headers'|cut -c1-420|tee "$E/fastlet.log" |tail -15
fi
if [[ -f "$START" && -d "$WORK" ]];then
  timeout 160 bash "$START" down >"$W/cleanup.log" 2>&1
  code=$?
  echo "Cleanup result $code"
  test "$code" = 0 || exit "$code"
  if test -s "$E/loop.dev"; then
    test ! -e "$WORK/fast-sandbox.img" || exit 2
    if mountpoint -q /var/lib/fast-sandbox; then exit 3; fi
    for i in {1..40}; do
      if ! sudo losetup --list -n -O BACK-FILE | grep -F "$WORK/fast-sandbox.img" >/dev/null; then
        echo "FASTLET_DISK removed"
        exit 0
      fi
      sleep 0.2
    done
    exit 4
  fi
fi
