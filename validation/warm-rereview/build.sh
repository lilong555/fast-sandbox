#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
ref(){ jq -r --arg f "$1" '.[$f]' "$d/refs.json"; }
test "$(git rev-parse HEAD)" = "$(ref head)"
test "$(git write-tree)" = "$(ref tree)"
git rev-parse HEAD HEAD^{tree}
if [ "$1" = test ]; then
  suite='TestReconcilePool_(UpdatedReplicas_UpgradeFromLegacyRawHashWithMixedNetworkPolicy|RecreateUpgradeWithPinnedAutomountAndNetworkPolicyChange)'
  go test -race -count=3 -v -run "^$suite$" ./extensions/controllers
  go test -race -count=1 ./extensions/... ./controllers/...
  git diff --exit-code HEAD
  test ! -e extensions/controllers/legacy_inventory_test.go
  cp "$d/legacy_inventory_test.go" extensions/controllers/
  trap 'rm -f extensions/controllers/legacy_inventory_test.go' EXIT
  go test -race -count=3 -v -run '^TestLegacy(Inventory|DefaultModes|RolloutWebhook)$' ./extensions/controllers
  go test -cpu=2 -run '^$' -bench '^BenchmarkLegacyInventory$' -benchtime=350ms -count=4 -benchmem ./extensions/controllers
else
  git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$(ref previous)"
  git checkout --detach "$(ref previous)"
  test "$(git write-tree)" = "$(ref previous_tree)"
  go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
  cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
  git checkout --detach "$(ref head)"
  go build -o "$RUNNER_TEMP/pr" ./cmd/agent-sandbox-controller
  git diff --exit-code HEAD
fi
