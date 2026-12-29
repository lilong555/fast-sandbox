#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
unset GITHUB_TOKEN GH_TOKEN
v="$GITHUB_WORKSPACE/validation/cube-drain"
cd "$GITHUB_WORKSPACE/source"
test "$(git rev-parse HEAD)" = 2e20c5e33cfc72febb80987eec03efe5af328c34
go version
python3 "$v/observe.py"
sudo apt-get update -qq -o Acquire::Retries=3
sudo apt-get install -y -qq --no-install-recommends clang llvm libbpf-dev libelf-dev pkg-config libseccomp-dev libssl-dev
export GOARCH=amd64 GOOS=linux CGO_ENABLED=1 GOMAXPROCS=3 CARGO_BUILD_JOBS=3
export GOPROXY='https://proxy.golang.org,direct'
export CARGO_NET_RETRY=4
export BPF2GO_CC=/usr/bin/clang BPF2GO_STRIP=/usr/bin/llvm-strip
export C_INCLUDE_PATH=/usr/include/x86_64-linux-gnu
/usr/bin/clang --version
(
    cd CubeNet/cubevs
    go mod download
    make gen
)
(
    cd cubecow
    cargo +stable build --release --locked --lib --quiet
    install -Dm 0644 target/release/libcubecow.a ../Cubelet/third_party/cubecow/lib/libcubecow.a
    install -Dm 0644 include/cubecow.h ../Cubelet/third_party/cubecow/include/cubecow.h
)
cd Cubelet
go mod download
go mod verify
go list -m github.com/containerd/containerd/v2
test "$(go list -m -f '{{.Version}}' github.com/containerd/containerd/v2)" = v2.2.2
go test -run '^(TestRunProbeCall|TestBoundedBuffer|TestAbortProbe|TestKillProbe)' -count=1 -v ./services/cubebox
mkdir "$RUNNER_TEMP/observer"
go build -trimpath -ldflags='-s -w -X github.com/tencentcloud/CubeSandbox/Cubelet/pkg/version.Version=v0.9.0-telemetry -X github.com/tencentcloud/CubeSandbox/Cubelet/pkg/version.Commit=2e20c5e33cfc72febb80987eec03efe5af328c34' -o "$RUNNER_TEMP/observer/cubelet" ./cmd/cubelet
cd "$RUNNER_TEMP/observer"
sha256sum cubelet |tee cubelet.sha256
file cubelet
ldd cubelet || true
