#!/usr/bin/env bash
set -euo pipefail
cd "$GITHUB_WORKSPACE/sglang"
out="$RUNNER_TEMP/results"
probe="$GITHUB_WORKSPACE/validation/sglang-contract"
api=python/sglang/api/v1/api_types.py
unset PROTOC
export CARGO_NET_RETRY=4
export CARGO_BUILD_JOBS=3
python -m pip install -q 'msgspec==0.23.0'
(
    cd rust
    rustc --version
    cargo --version
    cargo gen-api --locked
)
git diff --check
test "$(git diff --name-only)" = "$api"
test "$(git diff --numstat | cut -f1-2)" = $'1\t1'
git diff --full-index --binary -- "$api" | tee "$out/generated.diff"
git add -- "$api"
git write-tree | tee "$out/final.tree"
git diff --cached --check
echo "GENERATED_TREE $(git write-tree)"
git rev-parse ":$api" | tee "$out/final.blob"
git diff --cached --stat
(
    cd rust
    cargo gen-api --locked
    git diff --exit-code
    test -z "$(git ls-files --others --exclude-standard -- sglang-api-types/src/generated ../python/sglang/api/v1)"
    echo "GENERATION_STABLE $(git write-tree)"
    cargo test --locked -p sglang-api-codegen -p sglang-api-types | tee "$out/rust.txt"
    cargo fmt -p sglang-api-codegen -p sglang-api-types -- --check
    cargo clippy --locked -p sglang-api-codegen -p sglang-api-types --all-targets -- -D warnings
    mkdir -p sglang-api-types/examples
    test ! -e sglang-api-types/examples/info_roundtrip.rs
    cp "$probe/roundtrip.rs" sglang-api-types/examples/info_roundtrip.rs
    cargo build --locked -p sglang-api-types --example info_roundtrip
    rm sglang-api-types/examples/info_roundtrip.rs
)
python -B "$probe/parity.py"
git diff --exit-code
test "$(git write-tree)" = "$(cat "$out/final.tree")"
