#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
unset GH_TOKEN GITHUB_TOKEN
bash validation/cube-topology/count.sh
d="$GITHUB_WORKSPACE/validation/cube-topology"
cd source
test "$(git rev-parse HEAD)" = "$(jq -r .base "$d/pins.json")"
test "$(git rev-parse HEAD:hypervisor)" = c00089057d1e0d436721e1e27c6e4667915cddf9
echo "$(jq -r .after.sha256 "$d/pins.json")  $d/ceiling.diff" |sha256sum -c -
git apply --index "$d/ceiling.diff"
git diff --cached --check
test "$(git write-tree)" = "$(jq -r .after.tree "$d/pins.json")"
git write-tree
sudo timeout 150 apt-get update -qq -o Acquire::Retries=2 -o Acquire::http::Timeout=16
sudo timeout 150 apt-get install -y -qq --no-install-recommends libseccomp-dev libcap-ng-dev libssl-dev pkg-config protobuf-compiler libclang-dev libudev-dev libfdt-dev libelf-dev libcap-dev libaio-dev liburing-dev libnuma-dev
timeout 180 rustup toolchain install 1.77.2 --profile minimal --component rustfmt,clippy --no-self-update
rustc -Vv
export CARGO_NET_RETRY=4
cd hypervisor
cargo fmt -p arch -- --check
echo FORMAT_OK
lint() {
    local rc=0
    cargo clippy --locked --lib --keep-going -p arch -p cube-hypervisor --no-deps --message-format=json > "$RUNNER_TEMP/$1" || rc=$?
    echo "$rc" > "$RUNNER_TEMP/$1.rc"
    echo "CLIPPY_RESULT $1 $rc"
}
git -C .. apply -R --index "$d/ceiling.diff"
git diff --exit-code HEAD
lint stock
git -C .. apply --index "$d/ceiling.diff"
test "$(git -C .. write-tree)" = "$(jq -r .after.tree "$d/pins.json")"
lint candidate
compare=0
python3 "$d/compare.py" "$RUNNER_TEMP/stock" "$RUNNER_TEMP/candidate" || compare=$?
cmp "$RUNNER_TEMP/stock.rc" "$RUNNER_TEMP/candidate.rc" || compare=1
ktest() {
    sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --keep-groups --no-new-privs -- env -i \
        HOME="$HOME" PATH="$PATH" RUSTUP_TOOLCHAIN=1.77.2 CARGO_NET_RETRY=4 CARGO_BUILD_JOBS=4 \
        CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_INCREMENTAL=0 CARGO_NET_GIT_FETCH_WITH_CLI=true \
        cargo test --locked --no-fail-fast "$@"
}
component=0; full=0
ktest --lib --bins --features kvm || component=$?
ktest -p block_util --lib || component=$?
echo COMPONENT_STATUS "$component"
ktest --lib --bins --target x86_64-unknown-linux-gnu --workspace --features tdx --exclude net_util || full=$?
echo REMAINDER_STATUS "$full"
arch=x86_64-unknown-linux-gnu
cargo test --locked --lib --bins --target "$arch" -p net_util --no-run --message-format=json > "$RUNNER_TEMP/net.jsonl"
mapfile -t executables < <(jq -r 'select(.reason=="compiler-artifact" and .profile.test==true and .executable!=null and .target.name=="net_util")|.executable' "$RUNNER_TEMP/net.jsonl")
test "${#executables[@]}" = 1
fixture="${executables[0]}"
test "$(dirname "$fixture")" = "$PWD/target/$arch/debug/deps"
test -x "$fixture"
test -c /dev/net/tun
echo NET_NAMESPACE_BEGIN
sudo -n unshare --net -- env -i HOME="$RUNNER_TEMP" PATH=/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -eu -c 'ip link set lo up && exec "$1" --test-threads=1' test "$fixture"
echo NET_NAMESPACE_OK
git diff --exit-code
echo WORKSPACE_STATUS "$full"
test "$component" -eq 0 && test "$full" -eq 0 && test "$compare" -eq 0
