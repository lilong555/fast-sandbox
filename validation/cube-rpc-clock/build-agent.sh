#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
unset GH_TOKEN GITHUB_TOKEN
cd "$GITHUB_WORKSPACE/source"
export CUBE_VERSION=v0.9.0 CUBE_COMMIT=2e20c5e33cfc72febb80987eec03efe5af328c34
test "$(git rev-parse HEAD)" = "$CUBE_COMMIT"
python3 ../validation/cube-rpc-clock/guest.py
git diff --check
test "$(git diff --name-only)" = agent/src/rpc.rs
git diff --stat
sudo apt-get update -qq -o Acquire::Retries=3
sudo apt-get install -y -qq --no-install-recommends libcap-dev gperf libseccomp-dev libssl-dev pkg-config protobuf-compiler libclang-dev musl-tools e2fsprogs
rustup toolchain install 1.89.0 --profile minimal --target x86_64-unknown-linux-musl
export RUSTUP_TOOLCHAIN=1.89.0 CARGO_NET_RETRY=5 CARGO_BUILD_JOBS=3
export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 CARGO_PROFILE_RELEASE_LTO=false
export LIBSECCOMP_LINK_TYPE=static LIBSECCOMP_LIB_PATH="$RUNNER_TEMP/sc/lib"
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=musl-gcc
(
    cd "$RUNNER_TEMP"
    curl -fLsS --retry 4 https://github.com/seccomp/libseccomp/releases/download/v2.5.5/libseccomp-2.5.5.tar.gz -o libseccomp.tgz
    echo '248a2c8a4d9b9858aa6baf52712c34afefcf9c9e94b76dce02c1c9aa25fb3375  libseccomp.tgz'|sha256sum -c -
    tar xzf libseccomp.tgz
    cd libseccomp-2.5.5
    inc="-I/usr/include/x86_64-linux-musl -idirafter /usr/include -idirafter /usr/include/x86_64-linux-gnu"
    CC=musl-gcc ./configure --host=x86_64-linux-musl CPPFLAGS="$inc" CFLAGS="-O2 $inc" --disable-shared --enable-static --prefix="$RUNNER_TEMP/sc"
    make -j3 >"$RUNNER_TEMP/make.log"
    make install >"$RUNNER_TEMP/install-sc.log"
    test -e "$LIBSECCOMP_LIB_PATH/libseccomp.a"
)
(
    cd agent
    make src/version.rs
    export RUSTFLAGS="-C target-feature=+crt-static -C relocation-model=static -C link-arg=-static -C link-arg=-lpthread -C link-arg=-lm"
    cargo build --locked --release --target x86_64-unknown-linux-musl --features seccomp --bin cube-agent
    strip target/x86_64-unknown-linux-musl/release/cube-agent
)
export OUTPUT_DIR="$RUNNER_TEMP/agent-probe"
export ONE_CLICK_CUBE_AGENT_BIN="$PWD/agent/target/x86_64-unknown-linux-musl/release/cube-agent"
bash deploy/one-click/build-agent-ext4.sh
test -e "$OUTPUT_DIR/cube-agent.ext4"
cd "$OUTPUT_DIR"
sha256sum cube-agent.ext4 |tee image.sha256
debugfs -R 'dump /cube-agent /tmp/agent-probe-comparison' cube-agent.ext4
cmp /tmp/agent-probe-comparison "$ONE_CLICK_CUBE_AGENT_BIN"
echo PROBE_IMAGE_VERIFIED
