#!/usr/bin/env bash
set -euo pipefail
test "$(/usr/sbin/ip -o link | wc -l)" = 1
py=$1
root=$2
"$py" -m pytest -q -s -p no:cacheprovider pywork/tests/w3_replay_test.py
cd "$root"
"$py" -m pytest -q -s -p no:cacheprovider "$W3_LAB/w3-workspace/test_replay.py"
"$py" "$W3_LAB/w3-workspace/replay.py" go
