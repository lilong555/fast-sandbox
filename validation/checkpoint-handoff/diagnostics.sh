#!/usr/bin/env bash
set +e
source "$RUNNER_TEMP/round/env"
scope="${1:-summary}"
ns=opensandbox-dataplane
status() {
  printf 'SAMPLE seconds=%s ' "$SECONDS"
  kubectl -n "$ns" get pods -l app=sandbox-fastlet -o json |jq -c '[.items[] | {pod:.metadata.name,resources:[.spec.containers[]|{name,limits:.resources.limits}],status:[.status.containerStatuses[]|{name,ready,restartCount,reason:.lastState.terminated.reason,code:.lastState.terminated.exitCode,at:.lastState.terminated.finishedAt}]}]'
  kubectl -n "$ns" get sandboxes.sandbox.fast.io -o json|jq -c '[.items[]|{id:.metadata.name,uid:.metadata.uid,desired:.spec.state,state:.status.runtime.state,publish:.status.runtime.checkpoint.publishState,assigned:.status.placement.fastletName,plane:.status.dataPlane.state,reason:[.status.conditions[]?|{type,status,reason}]}]'
  ps -C firecracker -o pid=,rss=,etimes= || true
  df -h /var/lib/fast-sandbox /
}
collect() {
  pod="$(kubectl -n "$ns" get pods -l app=sandbox-fastlet -o jsonpath='{.items[0].metadata.name}')"
  [[ -n "$pod" ]] || return 0
  for mode in "" "--previous";do
   kubectl -n "$ns" logs "$pod" -c fastlet $mode --tail=500 2>/dev/null|grep -E 'panic:|fatal error|\.go:[0-9]+ \+0x|unexpected fault|runtime error|[Ff]ailed|^github.com/.*/fast-sandbox/|^runtime\.|^sync\.' |grep -Eiv 'token|password|secret|api.key|header|authorization|credential|cookie|argv|env=|Vault'|head -65|cut -c1-245
  done
  kubectl -n "$ns" exec "$pod" -c fastlet-proxy -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null|grep -Ei 'panic:|fatal error|\.go:[0-9]+ \+0x|failed|runtime error|snapshot.*(upload|publish|created)|paused runtime|checkpoint|admission' |grep -Eiv 'token|password|secret|api.key|header|authorization|credential|cookie|argv|env=|Vault'|tail -26|cut -c1-265
  kubectl -n "$ns" logs "$pod" -c egress --tail=300 2>/dev/null|grep -Ei 'panic:|fatal error|\.go:[0-9]+ \+0x|failed|runtime error|policy.*(export|snapshot)'|grep -Eiv 'token|password|secret|api.key|header|authorization|credential|cookie|argv|env=|Vault'|tail -8|cut -c1-200
  sudo dmesg -T 2>/dev/null|grep -iE 'oom-kill|out of memory|killed process|segfault.*(firecracker|fastlet)' |tail -12|cut -c1-260
}
status
if [[ "$scope" != summary ]]; then
 collect
 for t in 3 10 30 65;do
   if (( SECONDS < t )); then sleep "$((t-SECONDS))"; fi
   status
 done
 collect
fi
exit 0
