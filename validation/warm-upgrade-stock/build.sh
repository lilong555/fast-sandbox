#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
d="$RUNNER_TEMP/checks"
ref(){ jq -r --arg f "$1" '.[$f]' "$d/refs.json"; }
test "$(git rev-parse HEAD)" = "$(ref head)"
test "$(git write-tree)" = "$(ref tree)"
git rev-parse HEAD HEAD^{tree}
  git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$(ref previous)"
  git checkout --detach "$(ref previous)"
  test "$(git write-tree)" = "$(ref previous_tree)"
  go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
  cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
  git checkout --detach "$(ref head)"
  go build -o "$RUNNER_TEMP/pr" ./cmd/agent-sandbox-controller
  git diff --exit-code HEAD
