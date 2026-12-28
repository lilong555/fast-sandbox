#!/usr/bin/env bash
set -eu -o pipefail
unset GH_TOKEN GITHUB_TOKEN
merge=4985b544776eb55ed4bf5800912157c54f9a0ba8
old=8aa38cbe4561a1358fa2e085eb572d3f937077af
test "$(git rev-parse HEAD)" = "$merge"
test "$(git write-tree)" = "78f090ffd0be267b90e1a65ee663f273f68e2453"
go build -o "$RUNNER_TEMP/latest" ./cmd/agent-sandbox-controller
git fetch -q --depth=1 --no-tags https://github.com/kubernetes-sigs/agent-sandbox.git "$old"
git checkout --detach "$old"
go build -o "$RUNNER_TEMP/previous" ./cmd/agent-sandbox-controller
cp -r k8s/crds "$RUNNER_TEMP/previous-crds"
git checkout --detach "$merge"
