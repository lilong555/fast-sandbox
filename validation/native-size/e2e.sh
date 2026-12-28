#!/bin/bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test -s "$RUNNER_TEMP/guest.tar"
git diff --exit-code -- scripts/sandboxtemplate-e2e.sh
rc=0
log="$RUNNER_TEMP/native-local.log"
docker run --rm --privileged --network=none --device /dev/kvm:/dev/kvm --device /dev/net/tun:/dev/net/tun \
    --entrypoint /bin/bash -w /src -v "$PWD:/src:ro" -v "$(go env GOROOT):/toolchain:ro" \
    -v "$(go env GOMODCACHE):/go/pkg/mod:ro" -v "$RUNNER_TEMP/guest.tar:/input/guest.tar:ro" \
    -e GOROOT=/toolchain -e GOPATH=/go -e GOTOOLCHAIN=local -e GOPROXY=off -e CGO_ENABLED=0 -e GOFLAGS=-buildvcs=false \
    -e WORK=/local-check native-size:builder -c 'export PATH=/toolchain/bin:$PATH; bash scripts/sandboxtemplate-e2e.sh --local --image /input/guest.tar' >"$log" 2>&1 || rc=$?
echo "Original smoke check exit: $rc"
grep -E ' ok: | FAIL: |template usable|st-e2e.*(passed|failed)' "$log"|tee "$RUNNER_TEMP/measures/smoke.txt" || true
if [[ "$rc" != 1 ]] || [[ "$(grep -c ' FAIL:' "$log")" != 1 ]] || ! grep -q 'FAIL: manifest marks the template booted and restore-validated' "$log";then
 tail -50 "$log"|cut -c1-200; exit 1
fi
grep -q 'ok: snapshot restore produced a guest heartbeat' "$log"
grep -q 'ok: guest reached readiness' "$log"
