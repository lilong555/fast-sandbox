#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
checks="$RUNNER_TEMP/checks"
tip=25613a9a6ff61888b1da81f59eea9a3618103217
old=8aa38cbe4561a1358fa2e085eb572d3f937077af
test "$(git rev-parse HEAD)" = "$tip"
if [ "$1" = kind ];then
 git fetch -q --no-tags --depth=1 https://github.com/kubernetes-sigs/agent-sandbox.git "$old"
 git checkout --detach "$old"
 go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
 cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
 git checkout --detach "$tip"
else
 cp "$checks/legacy_inventory_test.go" extensions/controllers/
fi
for v in pr uid version; do
 if [ "$v" != pr ];then
   git apply --index "$checks/$v.diff"
   test "$(git write-tree)" = "$(cat "$checks/$v.tree")"
 fi
 echo "VERIFY $v $(git write-tree)"
 if [ "$1" = kind ];then
    go build -o "$RUNNER_TEMP/$v" ./cmd/agent-sandbox-controller
 else
    rc=0
    go test -race -count=3 -run '^TestLegacyInventory$' ./extensions/controllers >"$RUNNER_TEMP/check-$v" 2>&1 || rc=$?
    cat "$RUNNER_TEMP/check-$v"
    if [ "$v" = version ];then
      test "$rc" = 0
      go test -race -count=1 ./extensions/controllers/...
    else
      test "$rc" != 0
      grep -q 'legacy member .*old label matches current=true' "$RUNNER_TEMP/check-$v"
    fi
    go test -cpu=2 -run '^$' -bench '^BenchmarkLegacyInventory$' -benchtime=350ms -count=4 -benchmem ./extensions/controllers
 fi
done
