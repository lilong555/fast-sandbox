#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
test "$CUBE_RELEASE" = v0.9.1
test "$(findmnt -no FSTYPE /data/cubelet)" = xfs
unset GH_TOKEN GITHUB_TOKEN
d="$GITHUB_WORKSPACE/validation/cube-topology"
dir="$RUNNER_TEMP/tools"
( cd "$dir" && cmp checksums "$d/tools.sha256" && sha256sum -c "$d/tools.sha256" )
bin=/usr/local/services/cubetoolbox/cube-shim/bin/containerd-shim-cube-rs
test "$(sudo readlink -f "$bin")" = "$bin"
test -x "$bin"
cli=$(command -v cubecli || sudo find /usr/local/services -name cubecli -type f -print -quit)
test -x "$cli"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
sudo cp -p "$bin" "$dir/original"
sudo sha256sum "$bin"
restore() {
    sudo install -m 0755 "$dir/original" "$bin"
    sudo cmp "$dir/original" "$bin"
    echo ORIGINAL_SHIM_RESTORED
}
trap restore EXIT
python3 "$d/check.py"
bash run.sh
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
trap - EXIT
restore
echo NO_CONTAINERS
