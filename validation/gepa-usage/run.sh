#!/usr/bin/env bash
set -euo pipefail
d="$GITHUB_WORKSPACE/evidence/validation/gepa-usage"
cd "$GITHUB_WORKSPACE/project"
test "$(git rev-parse HEAD)" = 787d151907eaed16c68385b7e00fefbb2b8cf937
test "$(git write-tree)" = 0ea6d3b9f832ee6b564e4156d6eacdbd4f357349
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
exercise_batch_accounting main
git apply --index "$d/proposal.diff"
git diff --cached --check
test "$(git write-tree)" = 8ce09b8bf5db9f1e56d10a12222b0defd6ce0e43
git write-tree
exercise_batch_accounting proposal
uv run --no-sync ruff check
uv run --no-sync ruff format --check src/ tests/test_proposal_reflection_usage.py
uv run --no-sync pyright
uv run --no-sync pytest -q --tb=short -m 'not llm_live and not extra' tests/ >"$RUNNER_TEMP/suite" 2>&1 || { tail -42 "$RUNNER_TEMP/suite" | cut -c1-195; exit 1; }
tail -4 "$RUNNER_TEMP/suite"
git diff --exit-code HEAD -- uv.lock pyproject.toml
git diff --exit-code
