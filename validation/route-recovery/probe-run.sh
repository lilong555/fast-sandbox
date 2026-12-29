#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test -e "$W/ready"
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox && test "$KIND_CLUSTER" = native-latency && test "$RUNNER_ENVIRONMENT" = github-hosted
test "$(kubectl config current-context)" = kind-native-latency
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
unset GITHUB_TOKEN GH_TOKEN
bash diagnostics.sh summary
rc=0
timeout 600s python3 -u probe-peer.py || rc=$?
bash health.sh last || true
bash diagnostics.sh summary
exit "$rc"
