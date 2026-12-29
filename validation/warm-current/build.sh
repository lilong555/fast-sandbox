#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
merge=f740eab08e0845f83d9ffc39f40a126549a53e88
old=8aa38cbe4561a1358fa2e085eb572d3f937077af
test "$(git rev-parse HEAD)" = "$merge"
test "$(git write-tree)" = "$(cat "$d/pr.tree")"
suite=TestReconcilePool_UpdatedReplicas_UpgradeFromLegacyRawHashWithMixedNetworkPolicy
if [ "$1" = kind ]; then
 git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$old"
 git checkout --detach "$old"
 go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
 cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
 git checkout --detach "$merge"
else
 go test -race -count=3 -run "^$suite$" -v ./extensions/controllers
 git apply --index "$d/match-regression.diff"
 test "$(git write-tree)" = "$(cat "$d/match-regression.tree")"
 git apply --index -R "$d/match-regression.diff"
 cp "$d/legacy_inventory_test.go" extensions/controllers/
fi
for v in pr preserve; do
 if [ "$v" != pr ]; then git apply --index "$d/$v.diff"; fi
 test "$(git write-tree)" = "$(cat "$d/$v.tree")"
 echo "CHECK $v $(git write-tree)"
 if [ "$1" = kind ];then
    go build -o "$RUNNER_TEMP/$v" ./cmd/agent-sandbox-controller
 else
    git apply --index "$d/match-regression.diff"
    rc=0
    go test -race -v -count=3 -run "^($suite|TestLegacy(Inventory|DefaultModes|RolloutWebhook))$" ./extensions/controllers >"$RUNNER_TEMP/check-$v" 2>&1 || rc=$?
    cat "$RUNNER_TEMP/check-$v"
    if [ "$v" = preserve ];then
      test "$rc" = 0
      go test -race -count=1 ./extensions/controllers/...
    else
      test "$rc" != 0
      grep -q 'legacy member .*old label matches current=true' "$RUNNER_TEMP/check-$v"
      test "$(grep -Ec -- "--- FAIL: $suite/nil-to-explicit/pinned-(forward|reverse)" "$RUNNER_TEMP/check-$v")" -eq 6
      ! grep -q "WARNING: DATA RACE" "$RUNNER_TEMP/check-$v"
    fi
    go test -cpu=2 -run '^$' -bench '^BenchmarkLegacyInventory$' -benchtime=350ms -count=4 -benchmem ./extensions/controllers
    git apply --index -R "$d/match-regression.diff"
 fi
done
