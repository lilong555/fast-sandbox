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
cargo clippy --locked --lib --tests -p arch -p cube-hypervisor --no-deps --message-format=json > "$RUNNER_TEMP/lints"
python3 - "$RUNNER_TEMP/lints" <<'PY'
import json,sys
warnings=0
for line in open(sys.argv[1]):
    e=json.loads(line)
    if e["reason"]!="compiler-message":
        continue
    m=e['message']
    if m['level']=="error":
        print(m["rendered"])
        raise SystemExit(1)
    if m['level']=="warning":
        warnings+=1
        for s in m['spans']:
            if s['is_primary'] and s['file_name'].endswith('arch/src/x86_64/mod.rs'):
                print(s['file_name'],s['line_start'],m['message'])
                assert not (1180<=s['line_start']<1186 or 1271<=s['line_start']<1297)
print('CLIPPY_CHECK',warnings,'warnings across existing modules, 0 on added lines')
PY
cargo test --locked --lib --bins --features kvm
cargo test --locked -p block_util --lib
echo COMPONENT_SUITES_OK
sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --keep-groups --no-new-privs -- env -i \
  HOME="$HOME" PATH="$PATH" RUSTUP_TOOLCHAIN=1.77.2 CARGO_NET_RETRY=4 CARGO_BUILD_JOBS=4 \
  CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_INCREMENTAL=0 CARGO_NET_GIT_FETCH_WITH_CLI=true \
  cargo test --locked --lib --bins --target x86_64-unknown-linux-gnu --workspace --features tdx --no-fail-fast
git diff --exit-code
echo WORKSPACE_OK
