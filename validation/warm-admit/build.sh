#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
merge=f740eab08e0845f83d9ffc39f40a126549a53e88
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
fi
