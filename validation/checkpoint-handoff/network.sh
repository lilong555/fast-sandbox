#!/bin/bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-handoff && test -f "$W/ready"
kind version
kind get nodes --name "$KIND_CLUSTER"
for i in {1..60};do
 for selected in head drain;do
  rc=0
  if [[ "$selected" = head ]];then
    node=$(kind get nodes --name "$KIND_CLUSTER" 2>>"$W/nodes.err" | head -1) || rc=$?
  else
    node=$(kind get nodes --name "$KIND_CLUSTER" 2>>"$W/nodes.err" | sed -n '1p') || rc=$?
  fi
  printf '%s %s %s %s\n' "$i" "$selected" "$rc" "$node" >> "$E/node-read.txt"
 done
done
awk '{print $2,$3}' "$E/node-read.txt" |sort|uniq -c
