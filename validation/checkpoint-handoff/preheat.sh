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
kubectl -n "$RESOURCE_NS" get sandboxpool "$POOL_NAME" -o json | jq '.status.warmImages | map({cachedFastlets,phase})' |tee "$E/pool.json"
jq -e 'any(.[]; .cachedFastlets == 2)' "$E/pool.json"
for object in rootfs.ext4 vmstate.snap memory.snap;do
    manifest_ref="$(osb_api template get "$TEMPLATE_ID" -o json 2>/dev/null | jq -er '.status.manifest_ref')"
    build_dir="$(dirname "${manifest_ref#s3://$RUSTFS_BUCKET/}")"
    printf '%s ' "$object" >>"$E/sizes"
    rc stat --json "chain/$RUSTFS_BUCKET/$build_dir/$object" |jq -er '.size_bytes' >> "$E/sizes"
done
cat "$E/sizes"
sed -n '/^p2p_evidence() {/,/^}/p; /^dart_source_counters() {/,/^}/p' "$W/before.sh" >"$W/check-before.sh"
before=0
(
    source "$W/check-before.sh"
    failure_dump() { :; }
    p2p_evidence "original counters"
) >"$E/before.txt" 2>&1 || before=$?
cat "$E/before.txt"
if [[ "$before" -ne 0 ]]; then grep -Fq 'origin amplified:' "$E/before.txt"; fi
p2p_evidence "immediate" 2>&1 |tee "$E/preheat.txt"
sleep 20
p2p_evidence "settled" 2>&1 |tee -a "$E/preheat.txt"
(
    source "$W/check-before.sh"
    failure_dump() { :; }
    p2p_evidence "original after 20s"
) >>"$E/before.txt" 2>&1 || grep -Fq 'origin amplified:' "$E/before.txt"
tail -2 "$E/before.txt"
python3 - <<'ASSERT_COUNTS'
import os, re, json, pathlib
d=pathlib.Path(os.environ["E"])
size=sum(int(x.split()[1]) for x in (d/"sizes").read_text().splitlines())
amounts={n:[] for n in ["client","peer_in","origin_in"]}
for path in sorted(d.glob("*-counts.log")):
    raw=path.read_text()
    for direction,ns in amounts.items():
        ns.append(int(re.search(r'^dart_bytes_total\{direction="'+direction+r'"\} ([0-9]+)$',raw,re.M)[1]))
print("DART bytes",json.dumps(amounts))
assert amounts["client"]==[size,size]
assert size<=sum(amounts["origin_in"])<=size+16*2**20
assert sum(amounts["peer_in"])>0
(d/"transfers.json").write_text(json.dumps(dict(total=size,**amounts))+"\n")
ASSERT_COUNTS
