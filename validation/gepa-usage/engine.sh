#!/usr/bin/env bash
set -euo pipefail
d="$GITHUB_WORKSPACE/evidence/validation/gepa-usage"
cd "$GITHUB_WORKSPACE/project"
uv sync --locked --extra dev --python 3.11 -q
uv run --no-sync python -c "from importlib.metadata import version; print('LITELLM',version('litellm'))"
function validate_optimizer() {
  sudo unshare --net -- bash -eu -c '
    ip link set lo up
    test "$(ip -o link show|wc -l)" = 1
    test -z "$(ip -4 route show default)"
    exec sudo -u "$1" -- env -i PATH="$2" HOME="$3" LITELLM_LOCAL_MODEL_COST_MAP=True UV_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 DISABLE_COST_TRACKING=false "$4" run --no-sync python -u "$5/engine_probe.py" "$6"
  ' bash "$(id -un)" "$PATH" "$HOME" "$(command -v uv)" "$d" "$1"
}


test "$(git rev-parse HEAD)" = "$(jq -r .current "$d/versions.json")"
git apply --index "$d/proposal.diff"
git apply --index "$d/fix.diff"
git diff --cached --check
test "$(git write-tree)" = "$(jq -r .fix_merge "$d/versions.json")"
validate_optimizer fixed
git apply --index "$d/other.diff"
test "$(git write-tree)" = 3730fef945715be62a5e933d2cfb97083a427ee6
git write-tree
git diff --cached --check
validate_optimizer together
uv run --no-sync ruff check
uv run --no-sync pyright
uv run --no-sync pytest -q --tb=short -m 'not llm_live and not extra' tests/ >"$RUNNER_TEMP/suite" 2>&1 || { tail -42 "$RUNNER_TEMP/suite" | cut -c1-195; exit 1; }
tail -6 "$RUNNER_TEMP/suite"
git diff --exit-code HEAD -- uv.lock pyproject.toml
git diff --exit-code
