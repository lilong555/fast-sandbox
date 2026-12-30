#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_OS" = Linux
test "$RUNNER_ARCH" = X64
unset GITHUB_TOKEN GH_TOKEN
d=$GITHUB_WORKSPACE/validation/bun-ttl
cd "$GITHUB_WORKSPACE/source"
ref(){ jq -re "$1" "$d/refs.json"; }
current=$(git rev-parse HEAD)
echo "Source $current variant $VARIANT"
if test "$VARIANT" = tag;then
    test "$current" = "$(ref '.tag.sha')"
    test "$(git write-tree)" = "$(ref '.tag.tree')"
else
    test "$current" = "$(ref '.base')"
    test "$(git write-tree)" = "$(ref '.base_tree')"
fi
sudo apt-get -qq -o Acquire::Retries=3 update
sudo apt-get install -qq -y libcap-ng-dev protobuf-compiler iproute2
rustup toolchain install 1.96.1 --profile minimal --component rustfmt --component clippy
curl -fLSs --retry 3 --proto '=https' --proto-redir '=https' -o "$RUNNER_TEMP/bun.zip" "$(ref '.bun.assets[0].browser_download_url')"
echo "$(ref '.bun.assets[0].digest|sub("^sha256:";"")')  $RUNNER_TEMP/bun.zip" |sha256sum -c -
unzip -q "$RUNNER_TEMP/bun.zip" -d "$RUNNER_TEMP"
bun="$RUNNER_TEMP/bun-linux-x64/bun"
"$bun" --version
test "bun-v$("$bun" --version)" = "$(ref '.bun.tag_name')"
if [[ "$VARIANT" = solo || "$VARIANT" = paired ]];then
    echo "$(ref .original_sha256)  $d/../2313.diff" |sha256sum -c -
    git apply --index "$d/../2313.diff"
    test "$(git write-tree)" = "$(ref .solo)"
fi
if [[ "$VARIANT" = paired || "$VARIANT" = peer ]];then
    for sha in "$(ref .parent)" "$(ref .peer)";do
        git -c gc.auto=0 fetch --depth 1 --no-tags origin "$sha"
        test "$(git rev-parse FETCH_HEAD)" = "$sha"
    done
    git diff --binary --full-index "$(ref .parent)" "$(ref .peer)" >"$RUNNER_TEMP/peer.diff"
    git apply --3way --index "$RUNNER_TEMP/peer.diff"
    if [[ "$VARIANT" = paired ]]; then
        echo "RAW_TREE $(git write-tree)"
        test "$(git write-tree)" = "$(ref .joint)"
        if cargo check --locked -p microsandbox-network --lib >"$RUNNER_TEMP/check" 2>&1;then
            echo 'Expected a type mismatch in the unadjusted combination'
            exit 1
        fi
        tail -40 "$RUNNER_TEMP/check"
        grep -F 'error[E0063]' "$RUNNER_TEMP/check"
        grep -F 'error[E0308]' "$RUNNER_TEMP/check"
        echo "$(ref .join_sha256)  $d/join.diff" |sha256sum -c -
        git apply --index "$d/join.diff"
        test "$(git write-tree)" = "$(ref .paired)"
        echo "JOIN_COMPATIBILITY $(git write-tree)"
        echo "$(ref .setup_sha256)  $d/strict-tests.diff" |sha256sum -c -
        git apply --index "$d/strict-tests.diff"
        test "$(git write-tree)" = "$(ref .with_test_setup)"
        cargo test --locked -p microsandbox-network -- --test-threads=4 >"$RUNNER_TEMP/tests" 2>&1 || { tail -50 "$RUNNER_TEMP/tests"; exit 2; }
        grep 'test result:' "$RUNNER_TEMP/tests"
    else
        test "$(git write-tree)" = "$(ref .peer_only)"
    fi
fi
if [[ "$VARIANT" = solo ]];then
  echo "TLS_DNS_PR $current"
  cargo test --locked -p microsandbox-network -- --test-threads=4 >"$RUNNER_TEMP/tests" 2>&1 || { tail -60 "$RUNNER_TEMP/tests"; exit 2; }
  grep 'test result:' "$RUNNER_TEMP/tests"
fi
if [[ "$VARIANT" = solo || "$VARIANT" = paired ]];then
  cargo clippy --locked -p microsandbox-network --all-targets -- -D warnings >"$RUNNER_TEMP/lint" 2>&1 || { tail -50 "$RUNNER_TEMP/lint";exit 13; }
  echo 'CLIPPY_PASSED'
  cargo check --locked -p microsandbox-network --no-default-features --features intercept-identity
  cargo fmt --check -p microsandbox-network
  echo 'NETWORK_FMT_CHECK_OK'
fi
git diff --cached --check
echo "VERIFIED_TREE $(git write-tree)"
python3 - "$VARIANT" "$d/fixture.rs" <<'PY'
import sys,pathlib
source=pathlib.Path('crates/network/lib/engine/tls/proxy.rs')
original=source.read_text()
test=pathlib.Path(sys.argv[2]).read_text()
if sys.argv[1] in ('paired','peer'):
    assert test.count('SharedState::new(8)')==1
    test=test.replace('SharedState::new(8)','SharedState::builder(8).revalidation_grace(if strict { Duration::ZERO } else { Duration::from_secs(60) }).build()')
anchor='    fn host_bound_secret_config() -> SecretsConfig {'
assert original.count(anchor)==1
source.write_text(original.replace(anchor,test+'\n'+anchor))
PY
cargo test --locked -p microsandbox-network --lib --no-run --message-format=json >"$RUNNER_TEMP/build.jsonl" || {
    jq -r 'select(.reason=="compiler-message")|.message.rendered' "$RUNNER_TEMP/build.jsonl" |tail -110; exit 3;
}
bin=$(jq -r 'select(.reason=="compiler-artifact" and .executable!=null and .target.name=="microsandbox_network")|.executable' "$RUNNER_TEMP/build.jsonl")
test -x "$bin"
"$bin" --list |grep 'bun_client_reconnects'
cases='short long'
cases+=' rotate'
if [[ "$VARIANT" = paired || "$VARIANT" = peer ]];then cases+=' rotategrace';fi
for kind in $cases;do
    tmp=$(mktemp -d "$RUNNER_TEMP/cache.XXXXXXXX")
    printf "nameserver 127.0.0.1\noptions timeout:1 attempts:1 ndots:1\n" >"$tmp/dns"
    sudo timeout 95 unshare --net --mount --propagation private bash "$d/net.sh" "$(id -u)" "$(id -g)" "$tmp" "$bin" "$bun" "$d/client.js" "$kind" |tee "$tmp/report"
    grep -q "BUN_TEST_END $kind" "$tmp/report"
    test ! -e "$tmp/fixture-ca.crt"
    echo "ISOLATED_CLEAN $kind"
done
