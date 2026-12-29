#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
test "$CUBE_RELEASE" = v0.9.0
test -c /dev/kvm
unset GITHUB_TOKEN GH_TOKEN
cd "$GITHUB_WORKSPACE/validation/cube-version"
test "$(findmnt -no FSTYPE /data/cubelet)" = xfs
cd "$RUNNER_TEMP/observer"
sha256sum -c cubelet.sha256
unit=cube-sandbox-cubelet.service
bin=/usr/local/services/cubetoolbox/Cubelet/bin/cubelet
pid="$(systemctl show -p MainPID --value "$unit")"
test "$pid" -gt 1
test "$(sudo readlink -e "/proc/$pid/exe")" = "$bin"
cli=$(command -v cubecli || sudo find /usr/local/services -name cubecli -type f -print -quit)
test -x "$cli"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
test ! -e /data/log/Cubelet/version-observations.txt
sudo install -m 0600 /dev/null /data/log/Cubelet/version-observations.txt
sudo sha256sum "$bin"
sudo cp --preserve=mode "$bin" cubelet.stock
restore() {
    sudo systemctl stop "$unit"
    sudo install -m 0755 cubelet.stock "$bin"
    sudo systemctl start "$unit"
    sudo systemctl is-active "$unit"
    sudo cmp cubelet.stock "$bin"
    echo 'STOCK_RESTORED'
}
report() {
    sudo cat /data/log/Cubelet/version-observations.txt |grep -Eo 'OBSERVE_VERSION early=[0-9]+ expected=(true|false) late=[0-9]+ complete=(true|false) drained=(true|false) wait_us=[0-9]+' >"$RUNNER_TEMP/probes" || true
    cat "$RUNNER_TEMP/probes"
    echo "Observations: $(wc -l <"$RUNNER_TEMP/probes")"
}
trap 'report; restore' EXIT
sudo systemctl stop "$unit"
sudo install -m 0755 cubelet "$bin"
sudo systemctl start "$unit"
sudo systemctl is-active "$unit"
sudo sha256sum "$bin"
sudo cmp cubelet "$bin"
pid="$(systemctl show -p MainPID --value "$unit")"
test "$pid" -gt 1
sudo cmp cubelet "/proc/$pid/exe"
echo "LIVE_OBSERVER_OK"
(
  cd "$GITHUB_WORKSPACE/validation/cube-version"
  bash run.sh
)
report
test "$(wc -l <"$RUNNER_TEMP/probes")" -eq "$TRIALS"
cp "$RUNNER_TEMP/probes" "$RUNNER_TEMP/record/observations.txt"
trap - EXIT
restore
