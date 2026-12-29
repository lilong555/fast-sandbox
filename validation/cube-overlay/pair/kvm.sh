#!/usr/bin/env bash
set -euo pipefail
test "$(stat -c %G /dev/kvm)" = kvm
test "$RUNNER_ENVIRONMENT" = github-hosted
test ! -e /etc/cube
sudo mkdir /etc/cube
cleanup_setting() {
  rm -f /etc/cube/snapshot-resident-pages
  sudo rmdir /etc/cube
  echo "DISPOSABLE_CUBE_CONFIG_REMOVED"
}
trap cleanup_setting EXIT
sudo chown "$(id -u):$(stat -c %g /dev/kvm)" /etc/cube
sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --clear-groups --no-new-privs -- env -i \
  PATH=/usr/bin:/bin HOME="$HOME" GITHUB_WORKSPACE="$GITHUB_WORKSPACE" \
  RUNNER_TEMP="$RUNNER_TEMP" REFLINK_TEST_DIR="$REFLINK_TEST_DIR" TMPDIR="$TMPDIR" \
  /usr/bin/python3 -B -u "$GITHUB_WORKSPACE/checks/validation/cube-overlay/handoff.py"
