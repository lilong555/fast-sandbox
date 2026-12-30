#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
unset GH_TOKEN GITHUB_TOKEN
cd "$GITHUB_WORKSPACE/source"
test "$(git rev-parse HEAD)" = 79493324ff2da5a01f84c66c6be23170eb1a8597
git fetch -q --no-tags --depth=1 origin 17b9018af0481e320b0092173f8e8070a36aa187 e60c4e5844649f7518011cd8bb3aeaaddbca4712
git diff --binary --full-index 17b9018af0481e320b0092173f8e8070a36aa187 HEAD > "$RUNNER_TEMP/changes.diff"
git switch --quiet --detach e60c4e5844649f7518011cd8bb3aeaaddbca4712
git apply --3way --index "$RUNNER_TEMP/changes.diff"
test "$(git write-tree)" = 2a9518a9c95a8ebc7ff089a465660afc30201456
echo "SOURCES $(git rev-parse HEAD) $(git write-tree)"
cd CubeMaster
export GOMAXPROCS=3 GOWORK=off
go version
go mod download
go mod verify
mkdir -p "$RUNNER_TEMP/master"
go build -trimpath -ldflags='-s -w' -o "$RUNNER_TEMP/master/cubemaster" ./cmd/cubemaster
git diff --exit-code
cd "$RUNNER_TEMP/master"
sha256sum cubemaster |tee master.sha256
