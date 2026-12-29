#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
checks="$GITHUB_WORKSPACE/validation/server-rollback"
cd "$GITHUB_WORKSPACE/server"
test "$(git rev-parse HEAD)" = "$(jq -r .main "$checks/sources.json")"
export PYTHONPATH="$PWD/gguf-py"
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
ulimit -c 0
select_source() {
    local version="$1"
    printf '%s  %s\n' "$(jq -r --arg x "$version" '.[$x].sha256' "$checks/sources.json")" "$checks/$version.diff" | sha256sum -c -
    git apply --index "$checks/$version.diff"
    git diff --cached --check
    test "$(git write-tree)" = "$(jq -r --arg x "$version" '.[$x].tree' "$checks/sources.json")"
    git diff --exit-code
    echo "SOURCE $version $(git write-tree)"
}
case "$1" in
  setup)
    mkdir -p "$RUNNER_TEMP/fixtures"
    jq -r '.[] | [.id,.revision,.filename,.sha256] | @tsv' "$checks/models.json" |
    while IFS=$'\t' read -r project revision filename sum; do
        target="$RUNNER_TEMP/fixtures/$filename"
        curl -fsSL --retry 4 --retry-all-errors --max-time 120 "https://huggingface.co/$project/resolve/$revision/$filename" -o "$target"
        printf '%s  %s\n' "$sum" "$target" | sha256sum -c -
    done
    python -m pip install -q "numpy==2.2.6" "pyyaml" "tqdm" "requests" "sentencepiece" "packaging"
    python -c 'import gguf; print(gguf.__file__)'
    cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_BUILD_APP=OFF -DGGML_CCACHE=OFF
    ;;
  candidate|mechanical)
    select_source "$1"
    python "$checks/observe.py"
    git diff --check
    test "$(git diff --name-only)" = tools/server/server-context.cpp
    echo "INSTRUMENTED $1 $(git hash-object tools/server/server-context.cpp)"
    cmake --build build --target llama-server -j 3 > "$RUNNER_TEMP/compile.txt" 2>&1 || { tail -100 "$RUNNER_TEMP/compile.txt"; exit 1; }
    tail -5 "$RUNNER_TEMP/compile.txt"
    rc=0
    timeout 200s python -u "$checks/verify_media.py" "$1" || rc=$?
    git restore --worktree -- tools/server/server-context.cpp
    git apply --index --reverse "$checks/$1.diff"
    git diff --exit-code HEAD
    if pgrep -x llama-server >/dev/null; then echo "Leftover servers"; exit 2; fi
    echo "CLEAN $1 rc=$rc"
    exit "$rc"
    ;;
  style)
    select_source candidate
    python - <<'PY'
from pathlib import Path
import subprocess
import yaml
source = yaml.safe_load(Path(".github/workflows/code-style.yml").read_text())
for job in source["jobs"].values():
    for st in job["steps"]:
        if "run" in st:
            assert st["run"].startswith("python3 - << ")
            subprocess.run(["bash", "-eu", "-c", st["run"]], check=True)
PY
    editorconfig-checker
    python -m venv "$RUNNER_TEMP/styler"
    source "$RUNNER_TEMP/styler/bin/activate"
    printf '%s\n' 'torch==2.11.0+cpu' > "$RUNNER_TEMP/torch.txt"
    python -m pip install -q --upgrade pip
    python -m pip install -q -r requirements/requirements-all.txt -c "$RUNNER_TEMP/torch.txt" ty==0.0.100
    ty check --exit-zero-on-warning --output-format=github
    git diff --exit-code
    ;;
  *) exit 1;;
esac
