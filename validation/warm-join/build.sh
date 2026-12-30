#!/bin/bash
set -euo pipefail
unset GITHUB_TOKEN GH_TOKEN
d="$RUNNER_TEMP/checks"
ref(){ jq -r "$1" "$d/refs.json"; }
base="$(ref .base)"
test "$(git rev-parse HEAD)" = "$base"
go version
if [ "$1" = kind ]; then
  git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$(ref .previous)"
  git checkout --detach "$(ref .previous)"
  go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
  cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
  git checkout --detach "$base"
fi
apply_patch_checked(){
  local file=$1 result=$2
  echo "$(jq -r --arg path "$file.diff" '.sha256[$path]' "$d/refs.json")  $d/$file.diff" | sha256sum -c -
  git apply --index "$d/$file.diff"
  test "$(git write-tree)" = "$(ref ".trees.$result")"
  git diff --cached --check -- extensions/controllers
  echo "VERIFIED $result $(git write-tree)"
}
if [[ "$1" = solo ]];then
  apply_patch_checked solo solo
  go test -race -count=1 -timeout=15m ./extensions/... ./controllers/...
  go test -race -count=5 -shuffle=on -run 'Test(.*[Oo]rphan.*|.*[Cc]ache.*|ReconcilePool_MissingTemplate.*)' ./extensions/controllers
  git diff --exit-code
  exit 0
fi
apply_patch_checked rollout pair
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/pair" ./cmd/agent-sandbox-controller
else
  go test -race -count=1 -timeout=15m ./extensions/controllers/...
fi
apply_patch_checked orphans combined
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/combined" ./cmd/agent-sandbox-controller
else
  go test -race -count=1 -timeout=15m ./extensions/... ./controllers/...
  go test -race -count=5 -shuffle=on -run 'Test(.*[Oo]rphan.*|.*[Cc]ache.*|ReconcilePool_MissingTemplate.*|ReconcilePool_UpdatedReplicas_UpgradeFromLegacyRawHashWithMixedNetworkPolicy|ReconcilePool_RecreateUpgradeWithPinnedAutomountAndNetworkPolicyChange|SandboxClaim_RollingUpdate.*)' ./extensions/controllers
fi
git diff --exit-code
