#!/usr/bin/env bash
set -euo pipefail
base=816c77f9bdc630f0a41a07d9144ec4058d27e597
timings=fded56c2ac231109d44f9d18e478f1da2f80be44
routes=0bb3c0148062f6f17a50a075d854f350a778bc00
out="$RUNNER_TEMP/cold-work"
mkdir -p "$out" "$RUNNER_TEMP/shim-source"
src="$RUNNER_TEMP/shim-source"
git init -q "$src"
git -C "$src" fetch -q --no-tags --depth=1 https://github.com/opensandbox-group/OpenSandbox.git "$base"
git -C "$src" checkout -q --detach "$base"
git -C "$src" apply --index "$PWD/shim.diff"
git -C "$src" diff --cached --check
tree=$(git -C "$src" write-tree)
test "$tree" = 62cd557007f1e052dff223b34302bd428aea0ec7
echo "timings=$timings router=$routes base=$base tree=$tree"
cat sources.json
go build -C "$src/components/e2b-shim" -trimpath -o "$out/timed" "$PWD/timed.go"
cp budget_test.go "$src/components/e2b-shim/pkg/adapter/budget_test.go"
go test -C "$src/components/e2b-shim" -race -run '^TestReadinessBudgetBreakdown$' -count=3 -v ./pkg/adapter
go test -C "$src/components/e2b-shim" -race -shuffle=on -count=1 ./...
