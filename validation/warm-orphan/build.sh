#!/bin/bash
set -euo pipefail
unset GITHUB_TOKEN GH_TOKEN
checks="$RUNNER_TEMP/checks"
test "$(git rev-parse HEAD)" = 8aa38cbe4561a1358fa2e085eb572d3f937077af
go version
git apply --index "$checks/selection-rollout.diff"
test "$(git write-tree)" = 449ca7a24af71b49e713e686969c1b7c4aac5b96
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/pair" ./cmd/agent-sandbox-controller
fi
git apply --index "$checks/with-orphans.diff"
test "$(git write-tree)" = f1778c87ca3e64831bf013f0769c464f624733d7
git diff --cached --check -- extensions/controllers
if [ "$1" = kind ]; then
  go build -o "$RUNNER_TEMP/combined" ./cmd/agent-sandbox-controller
else
  go test -race -count=1 -timeout=15m ./extensions/controllers/...
  go test -race -count=5 -run 'Test(ReconcilePool_(MissingTemplate|Orphan)|.*[Oo]rphan.*|SandboxClaim_RollingUpdate|PickByNodeSpread)' ./extensions/controllers
fi
