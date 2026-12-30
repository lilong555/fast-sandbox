#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
unset GH_TOKEN GITHUB_TOKEN
cd "$GITHUB_WORKSPACE/source"
test "$(git rev-parse HEAD)" = 2e20c5e33cfc72febb80987eec03efe5af328c34
python3 ../validation/cube-stream-order/order.py
git diff --check
git diff --stat
test "$(git diff --name-only)" = $'CubeShim/shim/src/container/exec.rs\nCubeShim/shim/src/container/mod.rs'
sudo apt-get update -qq -o Acquire::Retries=3
sudo apt-get install -y -qq --no-install-recommends libseccomp-dev libcap-ng-dev libssl-dev pkg-config protobuf-compiler libclang-dev libudev-dev libfdt-dev
rustup toolchain install 1.77.2 --profile minimal
cd CubeShim
export CARGO_NET_RETRY=5 CARGO_BUILD_JOBS=3 CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 CARGO_PROFILE_RELEASE_LTO=false
export CUBE_VERSION=v0.9.0 CUBE_COMMIT=2e20c5e33cfc72febb80987eec03efe5af328c34
export CARGO_NET_GIT_FETCH_WITH_CLI=true
cargo +1.77.2 --version
cargo +1.77.2 build --locked --release -p containerd-shim-cube-rs
bin=target/release/containerd-shim-cube-rs
"$bin" --print-capabilities > "$RUNNER_TEMP/capabilities.json"
python3 scripts/check-component-capabilities.py "$RUNNER_TEMP/capabilities.json" cube-shim
mkdir "$RUNNER_TEMP/relay"
install -m 0755 "$bin" "$RUNNER_TEMP/relay/shim"
cd "$RUNNER_TEMP/relay"
strip shim
sha256sum shim | tee shim.sha256
ldd shim
