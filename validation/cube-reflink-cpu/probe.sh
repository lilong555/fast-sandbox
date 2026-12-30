#!/usr/bin/env bash
set -euo pipefail
cd "$GITHUB_WORKSPACE/source/hypervisor"
TMPDIR="$RUNNER_TEMP" cargo test -q --locked -p vmm --features kvm --lib reflink_overlay:: -- --test-threads=1 --nocapture 2>&1 | tee "$RUNNER_TEMP/reflink.log"
grep -F '0 failed' "$RUNNER_TEMP/reflink.log"
if grep -q 'skipping:' "$RUNNER_TEMP/reflink.log"; then exit 1; fi
TMPDIR="$RUNNER_TEMP" cargo test -q --locked --lib -p arch -p cube-hypervisor test_cpuid_topology_basic_limit
test "$(stat -c %G /dev/kvm)" = kvm
cd "$RUNNER_TEMP"
sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --clear-groups --no-new-privs -- env -i \
    PATH=/usr/bin:/bin HOME="$HOME" GITHUB_WORKSPACE="$GITHUB_WORKSPACE" \
    RUNNER_TEMP="$RUNNER_TEMP" REFLINK_TEST_DIR="$REFLINK_TEST_DIR" TMPDIR="$TMPDIR" \
    /usr/bin/python3 -B -u "$RUNNER_TEMP/pressure.py"
