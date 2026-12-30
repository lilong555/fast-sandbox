#!/usr/bin/env bash
set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ARCH" = X64
test -c /dev/kvm
test "$(stat -c %G /dev/kvm)" = kvm
uname -rm
LC_ALL=C lscpu | grep -E 'Model name:|Vendor ID:'
cc -std=c17 -D_GNU_SOURCE -Wall -Wextra -Werror -O2 -o "$RUNNER_TEMP/count" validation/cube-topology/count.c
sudo -n setpriv --reuid "$(id -u)" --regid "$(stat -c %g /dev/kvm)" --clear-groups --no-new-privs -- env -i "$RUNNER_TEMP/count"
rm -f "$RUNNER_TEMP/count"
