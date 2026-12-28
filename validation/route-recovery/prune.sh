#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
source "$OSB/scripts/fast-sandbox-env/lib.sh"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-latency
test -z "$(kubectl -n "$RESOURCE_NS" get sandboxes.sandbox.fast.io -o name)"
require_template_id
prune_artifact_store
df -h / /var/lib/fast-sandbox
