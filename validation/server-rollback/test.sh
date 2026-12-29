#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -n "$RUNNER_TEMP"
checks="$GITHUB_WORKSPACE/validation/server-rollback"
cd "$GITHUB_WORKSPACE/server"
test "$(git rev-parse HEAD)" = "$(jq -r .main "$checks/sources.json")"
export LLAMA_SERVER_BIN_PATH="$PWD/build/bin/llama-server"
export STORIES_MODEL="$RUNNER_TEMP/stories260K-f32.gguf"
export LLAMA_SERVER_TEST_PORT_BASE=18352
export PYTHONPATH="$PWD/tools/server/tests:$checks"
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1
ulimit -c 0
out="$RUNNER_TEMP/results"
mkdir -p "$out"
apply_input() {
    local name="$1"
    printf '%s  %s\n' "$(jq -r --arg x "$name" '.[$x].sha256' "$checks/sources.json")" "$checks/$name.diff" | sha256sum -c -
    git apply --index "$checks/$name.diff"
    git diff --cached --check
    test "$(git write-tree)" = "$(jq -r --arg x "$name" '.[$x].tree' "$checks/sources.json")"
    git diff --exit-code
    echo "SOURCE $name $(git write-tree)"
}
build_server() {
    cmake --build build --target llama-server -j 3 > "$RUNNER_TEMP/compile.txt" 2>&1 || { tail -100 "$RUNNER_TEMP/compile.txt"; exit 1; }
    tail -5 "$RUNNER_TEMP/compile.txt"
    "$LLAMA_SERVER_BIN_PATH" --version
    sha256sum "$LLAMA_SERVER_BIN_PATH"
}
check_tests() {
    local key="$1"
    shift
    local result=0
    echo "::group::$key"
    (cd tools/server/tests && timeout 300s python -m pytest -p pinned_model --tb=short -vv --durations=5 --basetemp="$out/$key" --junit-xml="$out/$key.xml" "$@") > "$out/$key.txt" 2>&1 || result=$?
    grep -E ' PASSED | FAILED | ERROR |\\.py:.*(Error|assert)|^E +| passed| failed|^FAILED|failed,|^=+.*in [0-9]+\\.' "$out/$key.txt" | tail -90 || true
    if [ "$result" != 0 ]; then tail -32 "$out/$key.txt"; fi
    echo "::endgroup::"
    echo "PYTEST $key $result"
    if pgrep -x llama-server >/dev/null; then echo "Leftover server after $key"; exit 2; fi
    test -f "$out/$key.xml" || exit 2
    return "$result"
}
case "$1" in
  prepare)
    apply_input candidate
    url=$(jq -r '.model | "https://huggingface.co/\(.id)/resolve/\(.revision)/\(.filename)"' "$checks/sources.json")
    curl -fsSL --retry 4 --retry-all-errors --max-time 120 "$url" -o "$STORIES_MODEL"
    printf '%s  %s\n' "$(jq -r .model.sha256 "$checks/sources.json")" "$STORIES_MODEL" | sha256sum -c -
    python -m pip install -q -r tools/server/tests/requirements.txt
    cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_BUILD_APP=OFF -DGGML_CCACHE=OFF
    build_server
    ;;
  candidate)
    test "$(git write-tree)" = "$(jq -r .candidate.tree "$checks/sources.json")"
    rc=0
    check_tests recovery unit/test_completion.py -k 'completion_batch_exception or completion_invalid_debug_failure_env' || rc=1
    check_tests slots unit/test_completion.py -k 'not checkpoint and not openai_library_stops and not completion_batch_exception and not completion_invalid_debug_failure_env' || rc=1
    check_tests pressure unit/test_kv_preempt.py unit/test_share_prompt.py -k 'not speculative and not checkpoint' || rc=1
    DRAFT=same check_tests draft unit/test_completion.py -k 'completion_batch_exception' || rc=1
    exit "$rc"
    ;;
  control)
    test "$(git write-tree)" = "$(jq -r .candidate.tree "$checks/sources.json")"
    git apply --index --reverse "$checks/candidate.diff"
    git diff --exit-code HEAD
    apply_input baseline
    build_server
    rc=0
    check_tests control unit/test_completion.py -k 'completion_batch_exception' || rc=$?
    test "$rc" = 1
    python "$checks/results.py" "$out"
    ;;
  *) exit 1 ;;
esac
