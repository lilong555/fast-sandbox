#!/usr/bin/env bash
set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --clear-groups --no-new-privs -- env -i \
  PATH=/usr/bin:/bin HOME="$HOME" GITHUB_WORKSPACE="$GITHUB_WORKSPACE" \
  RUNNER_TEMP="$RUNNER_TEMP" REFLINK_TEST_DIR="$REFLINK_TEST_DIR" TMPDIR="$TMPDIR" \
  /usr/bin/python3 -B -u "$GITHUB_WORKSPACE/validation/cube-topology/guest.py"
