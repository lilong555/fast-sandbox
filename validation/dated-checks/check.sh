#!/usr/bin/env bash
set -euo pipefail
git apply --index "$RUNNER_TEMP/checks/combined.diff"
git diff --cached --check
tree=$(git write-tree)
test "$(git rev-parse "$tree":sdks/sandbox/go)" = 039822d277da4ec4ab525faabb9998b1a44ecb1f
test "$tree" = 7b5a31123f6e1e850a66117d8cb7f0826c9b09e8
test "$(git rev-parse "$tree":components/execd)" = 93ffe837fb6d2dc2139201a57e4a97e64e24faa5
echo "SDK_COMBINATION $tree"
git diff --cached --stat
go version
cd sdks/sandbox/go
go test -count=1 ./...
go test -count=1 -run "^TestWakeRetry_" -v .
go test -count=8 -run '^(TestExecution_Text_SessionBlankLinesFromExecd|TestCodeExecutionStream|TestCodeInterpreter_ShellExitCode|TestSandboxBackgroundResultAcknowledgesStartup)' .
go vet ./...
go test -count=1 -v -run '^TestExecution_Text_(OverlongCommandLineFromExecd|SessionBlankLinesFromExecd)$' .
if [[ "$GO_TARGET" = "1.20.x" ]]; then exit; fi
go test -race -count=1 ./...
cp "$RUNNER_TEMP/checks/receipt_test.go" ./receipt_test.go
mkdir -p "$RUNNER_TEMP/bin"
CGO_ENABLED=0 go test -c -o "$RUNNER_TEMP/bin/sdk-check" .
cd ../../../components/execd
make build-session-gate build-launcher
go test -race -count=2 -run '^Test(BackgroundRunCompletesAfterFIFOAtExitCodePath|OpenIsolatedControlFile_RefusesFIFO|CancelCommandProcessGroup_.*|ForwardCommandSignal_.*|CommandTimeoutAndExitWithReaper)$' ./pkg/runtime
CGO_ENABLED=0 go build -trimpath -o "$RUNNER_TEMP/bin/execd" .
cp bin/opensandbox-{launcher,session-gate} "$RUNNER_TEMP/bin/"
cat >"$RUNNER_TEMP/bin/run" <<'CMD'
set -eu
mkdir -p /opt/opensandbox /usr/local/libexec
install -m 0555 /probe/opensandbox-* /opt/opensandbox/
install -m 0555 /probe/opensandbox-session-gate /usr/local/libexec/
cd /tmp
/probe/execd --access-token tok --init-auth --port 44772 >/tmp/service.log 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for i in $(seq 1 60);do
 if (echo >/dev/tcp/127.0.0.1/44772) 2>/dev/null;then break;fi
 sleep 0.1
done
kill -0 "$pid" || { tail -18 /tmp/service.log; exit 1; }
/probe/sdk-check -test.v -test.run '^TestLiveBackgroundReceipt$' -test.count=3 -test.timeout=90s
CMD
docker run --network=none --rm -v "$RUNNER_TEMP/bin:/probe:ro" ubuntu:24.04 bash /probe/run
