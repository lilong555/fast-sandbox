#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test -e "$W/ready"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
bash diagnostics.sh summary
rc=0
python3 -u cycles.py || rc=$?
if [[ "$rc" != 0 ]]; then bash diagnostics.sh summary;python3 finalize.py || true; fi
sudo dmesg -T |grep -i 'Memory cgroup out of memory: Killed process'|grep -E '\((fastlet|firecracker)\)'|cut -c1-220|tail -15 || true
exit "$rc"
