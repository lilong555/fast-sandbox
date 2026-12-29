#!/usr/bin/env bash
set -euo pipefail
d="$GITHUB_WORKSPACE/evidence/validation/gepa-usage"
cd "$GITHUB_WORKSPACE/project"
version=$1
if test "$version" = combined; then
  rev=current
else
  rev=head
fi
test "$(git rev-parse HEAD)" = "$(jq -r ".$rev" "$d/versions.json")"
uv sync --locked --extra dev --python 3.11 -q
uv run --no-sync python -c "from importlib.metadata import version; print('LITELLM',version('litellm'))"
function exercise_batch_accounting() {
  sudo unshare --net -- bash -eu -c '
    ip link set lo up
    test "$(ip -o link show|wc -l)" = 1
    test -z "$(ip -4 route show default)"
    exec sudo -u "$1" -- env -i PATH="$2" HOME="$3" LITELLM_LOCAL_MODEL_COST_MAP=True UV_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 DISABLE_COST_TRACKING=false "$4" run --no-sync python -u "$5/cases.py" "$6"
  ' bash "$(id -un)" "$PATH" "$HOME" "$(command -v uv)" "$d" "$1"
}

if test "$version" = combined; then
    uv run --no-sync ruff format --check src/ >"$RUNNER_TEMP/format-base" 2>&1 || test "$?" = 1
    grep -E 'Would reformat:| --> ' "$RUNNER_TEMP/format-base" |sort >"$RUNNER_TEMP/before" || true
    exercise_batch_accounting main
    git apply --index "$d/proposal.diff"
    git diff --cached --check
    test "$(git write-tree)" = "$(jq -r .current_merge "$d/versions.json")"
    git write-tree
    exercise_batch_accounting proposal
    git apply --index "$d/tests.diff"
    rc=0
    uv run --no-sync pytest -q --tb=short tests/test_proposal_reflection_usage.py -k failed_batch >"$RUNNER_TEMP/negative" 2>&1 || rc=$?
    tail -14 "$RUNNER_TEMP/negative"
    test "$rc" = 1
    grep -q '1 failed, 1 passed' "$RUNNER_TEMP/negative"
    git apply -R --index "$d/tests.diff"
    git apply --index "$d/fix.diff"
    test "$(git write-tree)" = "$(jq -r .fix_merge "$d/versions.json")"
    uv run --no-sync ruff format --check src/ >"$RUNNER_TEMP/format-fixed" 2>&1 || test "$?" = 1
    grep -E 'Would reformat:| --> ' "$RUNNER_TEMP/format-fixed" |sort >"$RUNNER_TEMP/after" || true
    cmp "$RUNNER_TEMP/before" "$RUNNER_TEMP/after"
    cat "$RUNNER_TEMP/after"
else
    git apply --index "$d/head-update.diff"
    test "$(git write-tree)" = "$(jq -r .fix_branch "$d/versions.json")"
fi
git write-tree
git diff --cached --check
git diff --cached --stat
exercise_batch_accounting fixed
uv run --no-sync ruff check
uv run --no-sync ruff format --check src/gepa/lm.py src/gepa/proposer/reflective_mutation/combee.py src/gepa/proposer/reflective_mutation/reflection_lm.py tests/test_proposal_reflection_usage.py
uv run --no-sync pyright
uv run --no-sync pytest -q --tb=short tests/test_lm.py tests/test_proposal_reflection_usage.py tests/test_reflection_cost_tracking.py tests/test_combee_reflection_lm.py tests/test_reflection_lm.py >"$RUNNER_TEMP/focused" 2>&1 || { tail -45 "$RUNNER_TEMP/focused" | cut -c1-200; exit 1; }
tail -5 "$RUNNER_TEMP/focused"
uv run --no-sync pytest -q --tb=short -m 'not llm_live and not extra' tests/ >"$RUNNER_TEMP/suite" 2>&1 || { tail -42 "$RUNNER_TEMP/suite" | cut -c1-195; exit 1; }
tail -6 "$RUNNER_TEMP/suite"
git diff --exit-code HEAD -- uv.lock pyproject.toml
git diff --exit-code
