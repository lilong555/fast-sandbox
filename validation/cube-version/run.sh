#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_ACTIONS" = true
unset GH_TOKEN GITHUB_TOKEN
case "$CUBE_RELEASE" in v0.9.0|v0.9.1) ;; *) exit 2;; esac
export MASTER_CLI=$(command -v cubemastercli || sudo find /usr/local/services -name cubemastercli -type f -print -quit)
export CUBE_CLI=$(command -v cubecli || sudo find /usr/local/services -name cubecli -type f -print -quit)
test -x "$MASTER_CLI"
test -x "$CUBE_CLI"
echo "Release $CUBE_RELEASE"
(cd "$RUNNER_TEMP/guest" && sha256sum -c envd.sha256)
chmod 0755 "$RUNNER_TEMP/guest/envd"
test "$("$RUNNER_TEMP/guest/envd" --version)" = 0.5.7
echo '99503343433d0b33e0e69830250a85b45a72ff8f8d6f9f24ac2cff9ff27433fc  envd' | (cd "$RUNNER_TEMP/guest" && sha256sum -c -)
sha256sum "$RUNNER_TEMP/guest/envd"
uname -rm
sudo sha256sum "$MASTER_CLI" "$CUBE_CLI"
sudo "$MASTER_CLI" template create-from-image --help | grep -E 'enable-inject-envd|envd-path|cpu |memory '
sudo "$CUBE_CLI" containerd-ctr containers list -q | wc -l
export E2B_API_URL=http://127.0.0.1:3000 E2B_SANDBOX_URL=http://127.0.0.1:80 E2B_API_KEY="e2b_$(openssl rand -hex 20)"
echo "::add-mask::$E2B_API_KEY"
export NO_PROXY=127.0.0.1,localhost
uv venv --python 3.12 "$RUNNER_TEMP/e2b"
uv pip install --python "$RUNNER_TEMP/e2b/bin/python" 'e2b==2.29.5'
echo "XFS $(findmnt -no FSTYPE /data/cubelet)"
for repo in docker.io/library/debian public.ecr.aws/docker/library/debian mirror.gcr.io/library/debian; do
    if docker pull -q "$repo:bookworm-slim"; then
        digest=$(docker inspect --format '{{index .RepoDigests 0}}' "$repo:bookworm-slim" | cut -d@ -f2)
        test -n "$digest"
        export GUEST_IMAGE="$repo@$digest"
        docker run --rm --network none "$repo:bookworm-slim" /bin/sh -ec 'test "$(id -u)" = 0 && ! id -u user 2>/dev/null && ! command -v envd && command -v sleep'
        break
    fi
done
test -n "$GUEST_IMAGE"
"$RUNNER_TEMP/e2b/bin/python" -u exercise.py
