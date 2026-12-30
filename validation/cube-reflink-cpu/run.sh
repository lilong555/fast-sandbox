#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
unset GH_TOKEN GITHUB_TOKEN
v="$GITHUB_WORKSPACE/checks/validation"
lab="$v/cube-reflink-cpu"
d="$v/cube-overlay"
cd "$GITHUB_WORKSPACE/source"
pin() { jq -er "$1" "$lab/pins.json"; }
test "$(git rev-parse HEAD)" = "$(pin .merged)"
test "$(git rev-parse HEAD^{tree})" = "$(pin .merge_tree)"
echo "$(pin .candidate.sha256)  $v/cube-topology/ceiling.diff" | sha256sum -c -
git apply --index "$v/cube-topology/ceiling.diff"
git diff --cached --check
test "$(git write-tree)" = "$(pin .combined_tree)"
test "$(git rev-parse :hypervisor/arch/src/x86_64/mod.rs)" = "$(pin .candidate.file)"
git rev-parse HEAD
git write-tree
sudo apt-get -o Acquire::Retries=3 update -qq
sudo apt-get -qq install -y --no-install-recommends xfsprogs libseccomp-dev libcap-ng-dev libssl-dev pkg-config libelf-dev libcap-dev cpio
rustup toolchain install 1.77.2 --profile minimal --no-self-update
rustc -Vv
(cd "$GITHUB_WORKSPACE/checks" && bash validation/cube-topology/count.sh)
cd hypervisor
cargo build --locked -q -p cube-hypervisor --bin cube-hypervisor
test -x target/debug/cube-hypervisor
sha256sum target/debug/cube-hypervisor
git diff --exit-code
cd "$RUNNER_TEMP"
python3 "$lab/generate.py"
curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' -o vmlinux "$(jq -er '.kernel.url' "$d/refs.json")"
echo "$(jq -er '.kernel.digest | sub("^sha256:";"")' "$d/refs.json")  vmlinux" | sha256sum -c -
for size in 448 576; do
    CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags="-s -w -X main.workload=$size" -o init init.go
    python3 "$d/ramfs.py"
    mv ramfs.cpio "ramfs-$size.cpio"
done
sha256sum init.go ramfs-*.cpio
bash "$d/volume.sh" bash "$lab/probe.sh"
test -z "$(pgrep -x cube-hypervisor || true)"
git -C "$GITHUB_WORKSPACE/source" diff --exit-code
echo NO_LIVE_VMM
