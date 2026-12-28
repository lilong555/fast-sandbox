#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
merge=4985b544776eb55ed4bf5800912157c54f9a0ba8
previous=8aa38cbe4561a1358fa2e085eb572d3f937077af
test "$(git rev-parse HEAD)" = "$merge"
test "$(git write-tree)" = "$(cat "$d/pr.tree")"
if [ "$1" = kind ]; then
 git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$previous"
 git checkout --detach "$previous"
 go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
 git checkout --detach "$merge"
 for v in pr scope preserve; do
  if [ "$v" != pr ];then git apply --index "$d/$v.diff"; fi
  test "$(git write-tree)" = "$(cat "$d/$v.tree")"
  echo "CHECK $v $(git write-tree)"
  go build -o "$RUNNER_TEMP/$v" ./cmd/agent-sandbox-controller
  if [ "$v" != pr ];then git apply --index -R "$d/$v.diff"; fi
 done
else
 git apply --index "$d/preserve.diff"
 test "$(git write-tree)" = "$(cat "$d/preserve.tree")"
 cp "$d/legacy_inventory_test.go" extensions/controllers/
 echo "CHECK preserve $(git write-tree)"
 go test -race -v -count=3 -run '^TestLegacy(Inventory|DefaultModes|RolloutWebhook)$' ./extensions/controllers
 go test -race -count=1 ./extensions/controllers/...
 go test -cpu=2 -run '^$' -bench '^BenchmarkLegacyInventory$' -benchtime=400ms -count=5 -benchmem ./extensions/controllers
fi
