#!/bin/bash
set -euo pipefail
unset GITHUB_TOKEN GH_TOKEN
checks="$RUNNER_TEMP/checks"
test "$(git rev-parse HEAD)" = 8aa38cbe4561a1358fa2e085eb572d3f937077af
go version
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
  cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
fi
git apply --index "$checks/rollout.diff"
test "$(git write-tree)" = 86401272e18015aa63207f98a61cd5323c1d1e8d
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/pair" ./cmd/agent-sandbox-controller
fi
git apply --index "$checks/orphans.diff"
test "$(git write-tree)" = 9874cc54324cbd4b6db4dbe9eee075ad16b96bc8
git diff --cached --check -- extensions/controllers
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/combined" ./cmd/agent-sandbox-controller
else
  go test -race -count=1 -timeout=15m ./extensions/controllers/...
  go test -race -count=5 -run 'Test(ReconcilePool_(MissingTemplate|Orphan)|.*[Oo]rphan.*|ReconcilePool_UpdatedReplicas_UpgradeFromLegacyRawHashWithMixedNetworkPolicy|SandboxClaim_RollingUpdate|PickByNodeSpread)' ./extensions/controllers
fi
