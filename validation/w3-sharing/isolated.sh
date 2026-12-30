#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = "lilong555/fast-sandbox"
test "$RUNNER_ENVIRONMENT" = "github-hosted"
unset GH_TOKEN GITHUB_TOKEN
lab="$PWD/checks/validation"
py="$RUNNER_TEMP/py/bin/python"
src="$PWD/gowork/pkg/agentscope/workspace/testdata/opensandbox"
out="$PWD/pywork/tests/fixtures/opensandbox"
test ! -e "$out"
python3 -B "$lab/w3-sharing/export.py" upstream gowork "$out"
cp "$lab/w3-sharing/replay_test.py" pywork/tests/w3_replay_test.py
cp "$lab/w3-workspace/consumer.py" "$out/consumer.py"
for file in case.json responses.json; do
    cmp "$src/$file" "$out/$file"
done
test "$(git -C gowork status --porcelain)" = ""
go vet -C gowork "$lab/w3-workspace/consumer.go"
go build -C gowork -race -o "$RUNNER_TEMP/consumer" "$lab/w3-workspace/consumer.go"
"$py" - <<'PY'
from importlib.metadata import version
import sys
assert sys.version_info[:2] == (3,11)
assert version('opensandbox') == '1.3.2'
print("CLIENTS",sys.version.split()[0],version("agentscope"),version("opensandbox"))
PY
sudo unshare --net -- bash -eu -c '
    ip link set lo up
    test "$(ip -o link | wc -l)" = 1
    test -z "$(ip -4 route show default)"
    test -z "$(ip -6 route show default)"
    ip -o link
    exec sudo -u "$1" -- env -i HOME="$2" PATH=/usr/bin:/bin W3_LAB="$3" GO_CONSUMER="$4" PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 bash -eu "$3/w3-sharing/run.sh" "$5" "$6"
' bash "$(id -un)" "$HOME" "$lab" "$RUNNER_TEMP/consumer" "$py" "$src"
test "$(git -C gowork status --porcelain)" = ""
