#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
unset GH_TOKEN GITHUB_TOKEN
v="$GITHUB_WORKSPACE/checks/validation"
d="$v/cube-pmem"
pin() { jq -er "$1" "$d/pins.json"; }
cd "$GITHUB_WORKSPACE/source"
file=$(pin .file)
test "$(git rev-parse HEAD)" = "$(pin .stock)"
test "$(git write-tree)" = "$(pin .stock_tree)"
test "$(git rev-parse HEAD:"$file")" = "$(pin .stock_blob)"
git fetch --quiet --depth=1 --no-tags https://github.com/TencentCloud/CubeSandbox.git "$(pin .pmem)"
test "$(git diff --name-only HEAD "$(pin .pmem)")" = "$file"
test "$(git rev-parse FETCH_HEAD:"$file")" = "$(pin .pmem_blob)"
echo "$(pin .cpu.sha256)  $v/cube-topology/ceiling.diff" | sha256sum -c -
git rev-parse HEAD FETCH_HEAD
(cd "$GITHUB_WORKSPACE/checks" && bash validation/cube-topology/count.sh)
sudo apt-get -o Acquire::Retries=3 update -qq
sudo apt-get -qq install -y --no-install-recommends xfsprogs strace libseccomp-dev libcap-ng-dev libssl-dev pkg-config libelf-dev libcap-dev cpio
rustup toolchain install 1.77.2 --profile minimal --no-self-update
rustc -Vv
strace -V
build_vmm() {
    test "$(git write-tree)" = "$(pin "$2")"
    git diff --exit-code
    git write-tree
    (cd hypervisor && cargo build --locked -q -p cube-hypervisor --bin cube-hypervisor)
    install -m 0755 hypervisor/target/debug/cube-hypervisor "$RUNNER_TEMP/vmm-$1"
    strip "$RUNNER_TEMP/vmm-$1"
    (cd "$RUNNER_TEMP" && sha256sum "vmm-$1")
}
build_vmm stock .stock_tree
git checkout -q --detach "$(pin .pmem)"
build_vmm pmem .pmem_tree
git apply --index "$v/cube-topology/ceiling.diff"
git diff --cached --check
build_vmm joint .joint
git diff --exit-code
cd "$RUNNER_TEMP"
curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' -o vmlinux "$(jq -er '.kernel.url' "$v/cube-overlay/refs.json")"
echo "$(jq -er '.kernel.digest | sub("^sha256:";"")' "$v/cube-overlay/refs.json")  vmlinux" | sha256sum -c -
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags="-s -w" -o init "$d/init.go"
python3 "$v/cube-overlay/ramfs.py"
sha256sum init ramfs.cpio
bash "$v/cube-overlay/volume.sh" bash "$d/guest.sh"
test -z "$(pgrep -x 'vmm-(stock|pmem|joint)' || true)"
echo NO_PMEM_VMM
