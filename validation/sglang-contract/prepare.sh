#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
cd "$GITHUB_WORKSPACE/sglang"
main=6af44a321b9abc1199461f1805ef71d3927eb194
head=4ac72173921c178f5613b82c9f86c2edc23aaa1e
base=5726ab3906cd8eb4afdf826631aee36f008b99e7
api=python/sglang/api/v1/api_types.py
test "$(git rev-parse HEAD)" = "$main"
git rev-parse HEAD
git update-ref refs/remotes/origin/main "$main"
git grep -n -e 'grpc_kv_events_block_size' -e 'decode_GetServerInfoResponse(' -e 'GetServerInfoResponse.from_json_value(' HEAD -- python rust proto test | cut -c1-210 | head -48
cp "$api" "$RUNNER_TEMP/main_api.py"
git -c http.version=HTTP/1.1 fetch --no-tags --depth=2 origin "$head"
test "$(git rev-parse FETCH_HEAD)" = "$head"
test "$(git rev-parse "$head^2")" = "$base"
git diff --full-index --binary "$base" "$head" > "$RUNNER_TEMP/current.diff"
git apply --3way --index "$RUNNER_TEMP/current.diff"
git diff --cached --check
git diff --cached --stat
git diff --exit-code
test "$(git write-tree)" = 2e63e1ed56d85f0ad699d341dcbe557fdc6f06f4
test "$(git hash-object "$api")" = 1acd338cf7acdc09008ed478c76541fcb3cc5549
cp "$api" "$RUNNER_TEMP/merged_api.py"
echo "MERGED_TREE $(git write-tree)"
mkdir -p "$RUNNER_TEMP/results"
if [[ "$1" == consume ]]; then
    git apply --index "$RUNNER_TEMP/results/generated.diff"
    test "$(git write-tree)" = "$(cat "$RUNNER_TEMP/results/final.tree")"
    echo "VERIFIED_TREE $(git write-tree)"
fi
git diff --cached --name-only > "$RUNNER_TEMP/changed.txt"
test "$(wc -l < "$RUNNER_TEMP/changed.txt")" = 4
