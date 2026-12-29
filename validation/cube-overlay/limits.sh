#!/usr/bin/env bash
set -euo pipefail
cd "$GITHUB_WORKSPACE/source/hypervisor"
f=vmm/src/reflink_overlay.rs
cp "$f" "$RUNNER_TEMP/overlay-under-test.rs"
trap 'cp "$RUNNER_TEMP/overlay-under-test.rs" "$f"' EXIT
echo >> "$f"
cat "$GITHUB_WORKSPACE/checks/validation/cube-overlay/thresholds.rs" >> "$f"
test "$(git diff --name-only)" = "hypervisor/$f"
cargo test -q --locked -p vmm --features kvm --lib reflink_overlay:: -- --test-threads=1 --nocapture 2>&1 | tee "$RUNNER_TEMP/limits.log"
test "$(grep -c 'LIMIT {' "$RUNNER_TEMP/limits.log")" = 10
grep -q 'BASE_UNCHANGED 2147483648 10' "$RUNNER_TEMP/limits.log"
grep -q '11 passed; 0 failed' "$RUNNER_TEMP/limits.log"
if grep -q 'skipping:' "$RUNNER_TEMP/limits.log"; then exit 1; fi
