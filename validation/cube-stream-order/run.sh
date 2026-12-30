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
sudo install -m 0600 /dev/null "$path"
restore() {
    sudo install -m 0755 "$RUNNER_TEMP/relay/original" "$bin"
    sudo cmp "$RUNNER_TEMP/relay/original" "$bin"
    echo SHIM_RESTORED
}
report() {
    sudo grep -E '^FIRST_READ stage=[a-z_]+ bytes=[0-9]+$' "$path" > "$RUNNER_TEMP/relay-trace" || true
    cat "$RUNNER_TEMP/relay-trace"
    sudo grep -E '^READ_ORDER mode=(dispatch|observe) signal=[a-z_]+ us=[0-9]+$' /data/log/Cubelet/read-order-log.txt >"$RUNNER_TEMP/order-trace" || true
    cat "$RUNNER_TEMP/order-trace"
    echo "READ_COUNT $(wc -l < "$RUNNER_TEMP/relay-trace")"
}
trap 'report; restore' EXIT
sudo install -m 0755 shim "$bin"
sudo cmp shim "$bin"
sudo sha256sum "$bin"
echo "SHIM_INSTALLED"
cd "$GITHUB_WORKSPACE/validation/cube-version"
sudo install -m 0600 /dev/null /data/log/Cubelet/read-order-log.txt
sudo install -m 0600 /dev/null /data/log/Cubelet/read-order.txt
python3 ../cube-stream-order/trials.py
git diff -- exercise.py
if [[ "$PATH_CASE" = drain ]]; then
    echo "9471c6fcb5dda9fdd48db705f07047cbb150db9c20a1f3b115104b6c40447399  $RUNNER_TEMP/observer/cubelet" | sha256sum -c -
    bash ../cube-drain/measure.sh
else
    test "$PATH_CASE" = release
    bash run.sh
fi
report
test "$(wc -l < "$RUNNER_TEMP/relay-trace")" = "$TRIALS"
test "$(wc -l < "$RUNNER_TEMP/order-trace")" = 20
cp "$RUNNER_TEMP/order-trace" "$RUNNER_TEMP/record/read-order.txt"
cp "$RUNNER_TEMP/relay-trace" "$RUNNER_TEMP/record/first-read.txt"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
trap - EXIT
cd "$RUNNER_TEMP/relay"
restore
