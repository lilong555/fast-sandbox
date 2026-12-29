#!/bin/bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test -s "$RUNNER_TEMP/guest.tar"
mkdir -p "$RUNNER_TEMP/go-smoke"
for pci in 0 1; do
 rc=0
 log="$RUNNER_TEMP/smoke-$pci.log"
 docker run --rm -v "$RUNNER_TEMP/go-smoke:/gocache" -e GOCACHE=/gocache --privileged --network=none --device /dev/kvm:/dev/kvm --device /dev/net/tun:/dev/net/tun \
    --entrypoint /bin/bash -w /src -v "$PWD:/src:ro" -v "$(go env GOROOT):/toolchain:ro" \
    -v "$(go env GOMODCACHE):/go/pkg/mod:ro" -v "$RUNNER_TEMP/guest.tar:/input/guest.tar:ro" \
    -e GOROOT=/toolchain -e GOPATH=/go -e GOTOOLCHAIN=local -e GOPROXY=off -e CGO_ENABLED=0 -e GOFLAGS=-buildvcs=false \
    -e FSB_NATIVE_PCI_ENABLED="$pci" -e WORK=/local-check native-size:builder -c 'export PATH=/toolchain/bin:$PATH; bash scripts/sandboxtemplate-e2e.sh --local --image /input/guest.tar' >"$log" 2>&1 || rc=$?

 echo "Local native smoke, PCI=$pci, exit=$rc"
 grep -E ' ok: | FAIL: |template usable|st-e2e.*(passed|failed)|E2E passed' "$log" | tee "$RUNNER_TEMP/measures/smoke-$pci.txt" || true
 if [[ "$rc" != 0 ]];then tail -40 "$log"|cut -c1-200;exit 1;fi
 grep -q 'ok: manifest lists the full native snapshot' "$log"
 grep -q 'ok: snapshot restore produced a guest heartbeat' "$log"
 grep -q 'ok: guest reached readiness' "$log"
 grep -q 'E2E passed' "$log"
done
