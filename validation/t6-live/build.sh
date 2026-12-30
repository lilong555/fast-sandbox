#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
unset GH_TOKEN GITHUB_TOKEN
base=cc7cb7c81c1129d1457476ae9283b232f98af67b
timings=fded56c2ac231109d44f9d18e478f1da2f80be44
ancestor=7326229381e795dd62f21ed70ceb1f6d26f9224f
src="$RUNNER_TEMP/shim-source"
mkdir -p "$src" "$RUNNER_TEMP/cold-work"
git init -q "$src"
repo=https://github.com/opensandbox-group/OpenSandbox.git
git -C "$src" fetch -q --no-tags --depth=1 "$repo" "$base"
git -C "$src" checkout -q --detach "$base"
expected=29920090fb7b1792cf2702bb29747c65da408395
case "$PROFILE" in
    default|readiness) ;;
    timed|timed30)
        git -C "$src" fetch -q --no-tags --depth=1 "$repo" "$timings" "$ancestor"
        git -C "$src" diff --binary "$ancestor" "$timings" | git -C "$src" apply --index
        expected=cb837f84bc7e2ff93f1f120b0143673b9c2d53c9
        ;;
    *) exit 2;;
esac
git -C "$src" diff --cached --check
tree=$(git -C "$src" write-tree)
test "$tree" = "$expected"
echo "SHIM_SOURCE $base $PROFILE $tree"
go build -C "$src/components/e2b-shim" -trimpath -o "$RUNNER_TEMP/cold-work/timed" "$PWD/lab.go"
go test -C "$src/components/e2b-shim" -race -shuffle=on -count=1 ./...
