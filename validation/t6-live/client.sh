#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
unset GH_TOKEN GITHUB_TOKEN
client=e75d278445bd410862e94529442e28bb3beb0005
path=components/e2b-shim/tests/t6-deepagents
mkdir -p "$RUNNER_TEMP/t6-client"
cd "$RUNNER_TEMP/t6-client"
curl -fsSL --retry 4 "https://codeload.github.com/HackenLee7/OpenSandbox/tar.gz/$client" -o "$RUNNER_TEMP/client.tar.gz"
tar --no-same-owner --no-same-permissions -xzf "$RUNNER_TEMP/client.tar.gz" --strip-components=5 "OpenSandbox-$client/$path"
echo 'c4d2578e58ca1f162cb41f8b24d585e598a615aeda9a184253cf0bca64ddc7f3  SHA256SUMS' | sha256sum -c -
sha256sum -c SHA256SUMS
echo "T6_CLIENT $client"
python -m venv "$RUNNER_TEMP/client"
source "$RUNNER_TEMP/client/bin/activate"
python -m pip install --disable-pip-version-check --only-binary=:all: -q -r requirements.txt
python -m pip check
python -m unittest -v test_orders
