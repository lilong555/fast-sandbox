#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true && test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$(git rev-parse HEAD)" = 4342d6987cfe856ab746ebfad43fe96f17768581
case "$VARIANT" in old|new) ;; *) exit 1 ;; esac
printf '%s  %s\n' "$(jq -r --arg v "$VARIANT" '.versions[$v].sha256' "$STEPS/probe-refs.json")" "$STEPS/probe-$VARIANT.diff" | sha256sum -c -
git apply --index "$STEPS/probe-$VARIANT.diff"
git diff --cached --check
test "$(git write-tree)" = "$(jq -r --arg v "$VARIANT" '.versions[$v].tree' "$STEPS/probe-refs.json")"
git write-tree | tee "$E/routes.tree"
git diff --exit-code -- .
echo "FASTLET_SOURCE $VARIANT $(git write-tree)"
