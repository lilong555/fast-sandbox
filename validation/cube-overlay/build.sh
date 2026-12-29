#!/usr/bin/env bash
set -euo pipefail
d="$GITHUB_WORKSPACE/checks/validation/cube-overlay"
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
test "$(stat -c %G /dev/kvm)" = kvm
cd "$GITHUB_WORKSPACE/source/hypervisor"
cargo build --locked -q -p cube-hypervisor --bin cube-hypervisor
test -x target/debug/cube-hypervisor
sha256sum target/debug/cube-hypervisor
cd "$RUNNER_TEMP"
curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' -o vmlinux "$(jq -r '.kernel.url' "$d/refs.json")"
echo "$(jq -r '.kernel.digest | sub("^sha256:";"")' "$d/refs.json")  vmlinux" | sha256sum -c -
file vmlinux
go version
for size in 448 576; do
CGO_ENABLED=0 GOARCH=amd64 GOOS=linux go build -trimpath -buildvcs=false -ldflags="-s -w -X main.workload=$size" -o init "$d/init.go"
python3 "$d/ramfs.py"
cpio -itv < ramfs.cpio
sha256sum init ramfs.cpio
mv ramfs.cpio "ramfs-$size.cpio"
done
