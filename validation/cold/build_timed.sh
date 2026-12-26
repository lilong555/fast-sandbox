#!/usr/bin/env bash
set -euo pipefail
base=80d6f547e4c07ae1ad24103e05d5027d70205d50
timings=fded56c2ac231109d44f9d18e478f1da2f80be44
routes=dd044ba54e14fe79db47ae3e297c739c9b6d1aa6
out="$RUNNER_TEMP/cold-work"
mkdir -p "$out" "$RUNNER_TEMP/shim-source"
src="$RUNNER_TEMP/shim-source"
git init -q "$src"
git -C "$src" fetch --no-tags --depth=128 https://github.com/opensandbox-group/OpenSandbox.git "$base" "$timings" "$routes"
git -C "$src" checkout --detach "$base"
for change in "$timings" "$routes"; do
  git -C "$src" diff --binary "$base...$change" -- components/e2b-shim | git -C "$src" apply --3way --index
done
git -C "$src" diff --cached --check
tree=$(git -C "$src" write-tree)
test "$tree" = 30d9fa58276145e040d20f95b2834c8531f39a4e
echo "timings=$timings router=$routes base=$base tree=$tree"
go build -C "$src/components/e2b-shim" -trimpath -o "$out/timed" "$PWD/timed.go"
cp budget_test.go "$src/components/e2b-shim/pkg/adapter/budget_test.go"
go test -C "$src/components/e2b-shim" -race -run '^TestReadinessBudgetBreakdown$' -count=3 -v ./pkg/adapter
go test -C "$src/components/e2b-shim" -race -shuffle=on -count=1 ./...
