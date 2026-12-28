#!/usr/bin/env bash
set -eu -o pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
merge=4985b544776eb55ed4bf5800912157c54f9a0ba8
old=8aa38cbe4561a1358fa2e085eb572d3f937077af
test "$(git rev-parse HEAD)" = "$merge"
test "$(git write-tree)" = "$(cat "$d/pr.tree")"
if [ "$1" = kind ]; then
 git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$old"
 git checkout --detach "$old"
 go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
 cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
 git checkout --detach "$merge"
else
 cp "$d/legacy_inventory_test.go" extensions/controllers/
fi
for v in pr scope; do
 if [ "$v" != pr ];then
   git apply --index "$d/$v.diff"
   test "$(git write-tree)" = "$(cat "$d/$v.tree")"
 fi
 echo "CHECK $v $(git write-tree)"
 if [ "$1" = kind ];then
    go build -o "$RUNNER_TEMP/$v" ./cmd/agent-sandbox-controller
 else
    rc=0
    go test -race -v -count=3 -run '^TestLegacy(Inventory|DefaultModes|RolloutWebhook)$' ./extensions/controllers >"$RUNNER_TEMP/check-$v" 2>&1 || rc=$?
    cat "$RUNNER_TEMP/check-$v"
    if [ "$v" = scope ];then
      test "$rc" = 0
      go test -race -count=1 ./extensions/controllers/...
    else
      test "$rc" != 0
      grep -q 'legacy member .*old label matches current=true' "$RUNNER_TEMP/check-$v"
    fi
    go test -cpu=2 -run '^$' -bench '^BenchmarkLegacyInventory$' -benchtime=400ms -count=5 -benchmem ./extensions/controllers
 fi
done
