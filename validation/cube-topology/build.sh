#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
unset GH_TOKEN GITHUB_TOKEN
bash validation/cube-topology/count.sh
d="$GITHUB_WORKSPACE/validation/cube-topology"
out="$RUNNER_TEMP/topology"
mkdir "$out"
echo "$2  $d/versions.diff" | sha256sum -c -
cd "$GITHUB_WORKSPACE/source"
test "$(git rev-parse HEAD)" = 5319e4467cbac041e1359ff377f3e60b175c3eb3
test "$(git rev-parse HEAD:hypervisor)" = c00089057d1e0d436721e1e27c6e4667915cddf9
test "$(git rev-parse HEAD:CubeShim)" = 4d1e112e13be72d5acbf44587e618bb0c3459ce2
sudo apt-get update -qq -o Acquire::Retries=2
sudo apt-get install -y -qq --no-install-recommends libseccomp-dev libcap-ng-dev libssl-dev pkg-config protobuf-compiler libclang-dev libudev-dev libfdt-dev libelf-dev libcap-dev
timeout 160 rustup toolchain install 1.77.2 --profile minimal --no-self-update
rustc -Vv
export CARGO_NET_RETRY=4
export CUBE_VERSION=v0.9.1
export CUBE_COMMIT="$(git rev-parse HEAD)"
build_vmm() {
    ( cd hypervisor && cargo build --locked -q -p cube-hypervisor --bin cube-hypervisor )
    install -m 0755 hypervisor/target/debug/cube-hypervisor "$out/vmm-$1"
    strip "$out/vmm-$1"
    echo "VMM_BUILT $1"
}
build_vmm stock
git diff --exit-code
git apply --index "$d/versions.diff"
git diff --cached --check
git diff --cached --stat
test "$(git write-tree)" = "$1"
git write-tree
build_vmm candidate
( cd CubeShim && cargo build --locked -q -p containerd-shim-cube-rs )
install -m 0755 CubeShim/target/debug/containerd-shim-cube-rs "$out/shim"
strip "$out/shim"
"$out/shim" --print-capabilities > "$RUNNER_TEMP/capabilities.json"
python3 CubeShim/scripts/check-component-capabilities.py "$RUNNER_TEMP/capabilities.json" cube-shim
git diff --exit-code
cd "$out"
sha256sum vmm-stock vmm-candidate shim |tee checksums
ldd shim
