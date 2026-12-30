#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
test -c /dev/kvm
test "$CUBE_RELEASE" = v0.9.0
test "$(findmnt -no FSTYPE /data/cubelet)" = xfs
unset GH_TOKEN GITHUB_TOKEN
bin=/usr/local/services/cubetoolbox/cube-shim/bin/containerd-shim-cube-rs
path=/data/log/Cubelet/version-first-read.txt
agent=/usr/local/services/cubetoolbox/cube-agent/cube-agent.ext4
( cd "$RUNNER_TEMP/agent-probe" && sha256sum -c image.sha256 )
test -s "$agent"
test "$(sudo readlink -f "$agent")" = "$agent"
test -x "$bin"
test ! -e "$path"
test "$(sudo readlink -f "$bin")" = "$bin"
cli=$(command -v cubecli || sudo find /usr/local/services -name cubecli -type f -print -quit)
test -x "$cli"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
cd "$RUNNER_TEMP/relay"
sha256sum -c shim.sha256
sudo sha256sum "$bin"
sudo cp -p "$bin" original
sudo cp -p "$agent" agent-original
sudo sha256sum "$agent"
sudo install -m 0600 /dev/null "$path"
restore() {
    sudo install -m 0755 "$RUNNER_TEMP/relay/original" "$bin"
    sudo cmp "$RUNNER_TEMP/relay/original" "$bin"
    echo SHIM_RESTORED
    sudo cp -p "$RUNNER_TEMP/relay/agent-original" "$agent"
    sudo cmp "$RUNNER_TEMP/relay/agent-original" "$agent"
    echo GUEST_RESTORED
}
report() {
    sudo grep -E '^FIRST_READ stage=[a-z_]+ bytes=[0-9]+$' "$path" > "$RUNNER_TEMP/relay-trace" || true
    sudo grep -E '^(FIRST_READ stage=[a-z_]+ bytes=[0-9]+|GUEST_SEQUENCE [0-9]+(,[0-9]+){7})$' "$path" >"$RUNNER_TEMP/guest-trace" || true
    cat "$RUNNER_TEMP/guest-trace"
    echo "READ_COUNT $(wc -l < "$RUNNER_TEMP/relay-trace")"
}
trap 'report; restore' EXIT
sudo install -m 0755 shim "$bin"
sudo cmp shim "$bin"
sudo sha256sum "$bin"
echo "SHIM_INSTALLED"
sudo install -m 0644 "$RUNNER_TEMP/agent-probe/cube-agent.ext4" "$agent"
sudo cmp "$RUNNER_TEMP/agent-probe/cube-agent.ext4" "$agent"
sudo sha256sum "$agent"
echo GUEST_INSTALLED
cd "$GITHUB_WORKSPACE/validation/cube-version"
if [[ "$PATH_CASE" = drain ]]; then
    echo "9471c6fcb5dda9fdd48db705f07047cbb150db9c20a1f3b115104b6c40447399  $RUNNER_TEMP/observer/cubelet" | sha256sum -c -
    bash ../cube-drain/measure.sh
else
    test "$PATH_CASE" = release
    bash run.sh
fi
report
test "$(wc -l < "$RUNNER_TEMP/relay-trace")" = "$TRIALS"
cp "$RUNNER_TEMP/guest-trace" "$RUNNER_TEMP/record/guest-sequence.txt"
python3 - "$RUNNER_TEMP/guest-trace" <<'PY'
from pathlib import Path
import sys
lines=Path(sys.argv[1]).read_text().splitlines()
fails=sum("stage=invalid_exec" in x for x in lines)
print("LOOKUP_MISSES",fails)
assert sum(x.startswith("GUEST_SEQUENCE ") for x in lines)==fails
for i,line in enumerate(lines):
    if "stage=invalid_exec" in line:
        assert lines[i+1].startswith("GUEST_SEQUENCE ")
        fields=[int(x) for x in lines[i+1].split()[1].split(",")]
        assert len(fields)==len(set(fields))==8 and 0 not in fields
        assert fields[:5]==sorted(fields[:5]) and fields[5:]==sorted(fields[5:])
PY
cp "$RUNNER_TEMP/relay-trace" "$RUNNER_TEMP/record/first-read.txt"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
trap - EXIT
cd "$RUNNER_TEMP/relay"
restore
