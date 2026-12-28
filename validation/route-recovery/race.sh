#!/usr/bin/env bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
cd "$GITHUB_WORKSPACE"
test "$(git rev-parse HEAD)" = 73595261578818bfdd81a248fa292c361d9cf0b9
checks="$RUNNER_TEMP/checks"
for variant in isolate heal both; do
  git apply --index "$checks/r-$variant.diff"
  test "$(git write-tree)" = "$(cat "$checks/r-$variant.tree")"
  echo "Testing $variant on $(git write-tree)"
  go test -race -count=1 ./cmd/fastlet ./internal/fastlet/sandbox ./internal/fastlet/server
  if [ "$variant" = both ]; then
    go test -race -count=5 -shuffle=on -run 'Test(BackendFailedRouteSuspension|BackendStaleRouteSuspension|ReconcileUnavailableProxyRoutes|.*[Rr]oute.*)' ./cmd/fastlet ./internal/fastlet/sandbox
  fi
  git apply --index -R "$checks/r-$variant.diff"
  git diff --exit-code HEAD -- .
done
