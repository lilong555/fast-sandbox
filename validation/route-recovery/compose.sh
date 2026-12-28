#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true && test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$(git rev-parse HEAD)" = 73595261578818bfdd81a248fa292c361d9cf0b9
case "$VARIANT" in
  base) ;;
  isolate|heal|both) git apply --index "$STEPS/r-$VARIANT.diff" ;;
  *) exit 1 ;;
esac
test "$(git write-tree)" = "$(cat "$STEPS/r-$VARIANT.tree")"
git write-tree | tee "$E/routes.tree"
printf '%s\n' "$VARIANT" >"$E/variant"
git diff --cached --check
python3 "$STEPS/instrument.py"
