#!/bin/bash
set -euo pipefail
unset GITHUB_TOKEN GH_TOKEN
checks="$RUNNER_TEMP/checks"
src=extensions/controllers/sandboxclaim_controller.go
test "$(git rev-parse HEAD)" = 8aa38cbe4561a1358fa2e085eb572d3f937077af
build() {
    local target="$1"
    echo "MANAGER $target $(git write-tree)"
    cp "$src" "$RUNNER_TEMP/pre.go"
    cp "$checks/observe.go" extensions/controllers/selection_measurement.go
    sed -i -E 's/r\.WarmSandboxQueue\.GetWithStrategy\(namespacedWarmPoolName, (pickSmart|pickByNodeSpread)\)/timedPop(r.WarmSandboxQueue, namespacedWarmPoolName, \1, claim.Name)/' "$src"
    test "$(grep -c 'timedPop(' "$src")" = 1
    go build -o "$RUNNER_TEMP/manager-$target" ./cmd/agent-sandbox-controller
    cp "$RUNNER_TEMP/pre.go" "$src"
    rm extensions/controllers/selection_measurement.go
    git diff --exit-code -- extensions/controllers
}
go version
if [ "$1" = kind ];then build main; fi
git apply --index "$checks/q2791.diff"
test "$(git write-tree)" = 94d44a376c0ed0b73a99351ddfe6708a9cd96389
if [ "$1" = kind ];then
 build selector
else
 go test -race -count=3 -run 'Test(PickByNodeSpread|SimpleSandboxQueue|SynchronizedQueue)' ./extensions/controllers/queue ./extensions/controllers
fi
git apply -R --index "$checks/q2791.diff"
git apply --index "$checks/q2571.diff"
test "$(git write-tree)" = 78f090ffd0be267b90e1a65ee663f273f68e2453
if [ "$1" = kind ];then build rolling; fi
for variant in paired outside;do
 git apply --index "$checks/$variant.diff"
 git diff --cached --check -- extensions/controllers
 if [ "$1" = kind ];then
  build "$variant"
 else
  echo "$variant $(git write-tree)"
  go test -race -count=3 -run 'Test(PickByNodeSpread|SimpleSandboxQueue|SynchronizedQueue|SandboxClaim_RollingUpdate|.*[gG]etCandidate)' ./extensions/controllers/queue ./extensions/controllers
 fi
done
