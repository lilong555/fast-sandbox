#!/bin/bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]
test "$(git rev-parse HEAD)" = 4c574432be36a6e54ca966b3f50c1153b4fed04e
test -c /dev/kvm && test -c /dev/net/tun
mkdir -p "$RUNNER_TEMP/measures" .build/linux-amd64
go version
go test -count=1 ./cmd/sandboxtemplate-builder ./internal/artifacts ./internal/guestcontrol
CGO_ENABLED=0 go build -trimpath -o .build/linux-amd64/ ./cmd/{sandboxtemplate-builder,fsb-guest-control}
sed -e '/^FROM .* AS oci-tools$/d' -e '/^COPY --from=oci-tools /d' \
    -e '/^FROM golang:.* AS builder-build/,/^FROM ubuntu:/ { /^FROM ubuntu:/!d; }' \
    -e 's@COPY --from=builder-build /out/@COPY .build/linux-amd64/@g' \
    build/Dockerfile.sandboxtemplate-builder >"$RUNNER_TEMP/native.Dockerfile"
docker build -q -f "$RUNNER_TEMP/native.Dockerfile" -t native-size:builder .
docker run --rm --network=none --entrypoint /bin/bash native-size:builder -c 'firecracker --version && echo "oci2rootfs revision $OCI2ROOTFS_REV"'
git diff --exit-code
df -h /

bash -n scripts/sandboxtemplate-e2e.sh
bash -n scripts/integration-env.sh
