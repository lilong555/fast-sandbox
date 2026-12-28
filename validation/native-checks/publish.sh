#!/bin/bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test -s "$RUNNER_TEMP/guest.tar"
WORK=$(mktemp -d "$RUNNER_TEMP/check-publish-XXXXXX")
MINIO_BUCKET=sandbox-images
SBX_IMAGE=native-size:guest
export MINIO_ROOT_USER="u$(openssl rand -hex 7)" MINIO_ROOT_PASSWORD="$(openssl rand -hex 24)"
echo "::add-mask::$MINIO_ROOT_PASSWORD"
echo "::add-mask::$MINIO_ROOT_USER"
network="size-$GITHUB_RUN_ID"
container="storage-$GITHUB_RUN_ID"
mkdir -p "$WORK/mc-config" "$WORK/build" "$WORK/cred"
chmod 0700 "$WORK/cred"
docker network create "$network"
trap 'docker rm -f "$container" >/dev/null 2>&1 || true; docker network rm "$network" >/dev/null || true' EXIT
test -x "$RUNNER_TEMP/bin/mc"
test -x "$RUNNER_TEMP/bin/minio"
# Use locally built images in this disposable job. Both binaries run in an isolated test network.
for app in mc minio;do
  cat >"$RUNNER_TEMP/bin/$app.Dockerfile" <<DOCKERFILE
FROM ubuntu:24.04
ENV HOME=/root
COPY $app /usr/bin/$app
ENTRYPOINT ["/usr/bin/$app"]
DOCKERFILE
  docker build -q -f "$RUNNER_TEMP/bin/$app.Dockerfile" -t "minio/$app:latest" "$RUNNER_TEMP/bin"
  docker run --rm --network=none "minio/$app" --version |sed -n "1,5p"
done
docker run -d --name "$container" --network "$network" --network-alias storage \
 -p 127.0.0.1:19000:9000 -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD minio/minio:latest server /data --console-address :9001
curl -sSf --retry 15 --retry-all-errors --retry-delay 1 http://127.0.0.1:19000/minio/health/ready
git show HEAD:scripts/integration-env.sh >"$WORK/initial.sh"
extract() {
 sed -n -e '/^mc() { /p' -e '/^pass() { /p' -e '/^fail() { /p' -e '/^assert_publish_layout() {/,/^}$/p' "$1"
}
extract "$WORK/initial.sh" >"$WORK/baseline.sh"
extract scripts/integration-env.sh >"$WORK/probe.sh"
source "$WORK/probe.sh"
mc alias set chain http://127.0.0.1:19000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc mb "chain/$MINIO_BUCKET" >/dev/null
mc stat "chain/$MINIO_BUCKET" >/dev/null
printf %s "$MINIO_ROOT_USER" >"$WORK/cred/accessKeyId"
printf %s "$MINIO_ROOT_PASSWORD" >"$WORK/cred/secretAccessKey"
printf %s "http://storage:9000" >"$WORK/cred/endpoint"
printf %s "us-east-1" >"$WORK/cred/region"
spec='{"image":"native-size:guest","kernel":"vmlinux.bin","machine":{"vcpu":"1","memory":"512Mi"},"init":"/usr/local/sbin/sandbox-init","entrypoint":["/bin/sh","-c","exec tail -f /dev/null"],"readiness":{"warmupSeconds":4},"output":{"rootfsSize":"2Gi","format":"native","publish":"s3://sandbox-images/publish"}}'
docker run --rm --privileged --network "$network" --device /dev/kvm:/dev/kvm --device /dev/net/tun:/dev/net/tun \
 -v "$RUNNER_TEMP/guest.tar:/input/guest.tar:ro" -v "$WORK/build:/build" -v "$WORK/cred:/cred:ro" \
 -e SANDBOX_TEMPLATE_SPEC="$spec" -e SANDBOX_TEMPLATE_WORKDIR=/build -e SANDBOX_TEMPLATE_IMAGE_TAR=/input/guest.tar \
 -e SANDBOX_TEMPLATE_PUBLISH_SECRET_DIR=/cred -e POD_NAME=e2e-pod -e POD_NAMESPACE=default native-size:builder
sudo grep -q 'SANDBOX_READY' "$WORK/build/boot.console.log"
sudo grep -q 'SANDBOX_HEARTBEAT' "$WORK/build/restore.console.log"
manifest="$RUNNER_TEMP/measures/manifest.json"
sudo cat "$WORK/build/manifest.json" > "$manifest"
jq -e '{runtime, machine,files:(.files|keys),hasValidation:has("validation")}' "$manifest"
(
  source "$WORK/baseline.sh"
  assert_publish_layout
) >"$WORK/baseline.log" 2>&1 && { echo 'unexpected baseline pass'; exit 1; } || true
cat "$WORK/baseline.log"
grep -Fq 'manifest.machine.vcpu != 1' "$WORK/baseline.log"
if jq -e '.validation.booted == true and .validation.restored == true' "$manifest"; then exit 1; fi
echo "The original boot flags are absent despite both guest markers"
assert_publish_layout
echo "Verified a real native template on MinIO"
predicate=$(sed -n "/^    assert \"manifest lists the full native snapshot\"/p" scripts/sandboxtemplate-e2e.sh|cut -d"'" -f2)
test -n "$predicate"
jq -e "$predicate" "$manifest" >/dev/null
for key in rootfs.ext4 memory.snap vmstate.snap;do
  if jq --arg k "$key" 'del(.files[$k])' "$manifest" |jq -e "$predicate" >/dev/null;then exit 1;fi
  echo "Rejected missing manifest member $key"
done
export AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD" AWS_REGION=us-east-1 AWS_REQUEST_CHECKSUM_CALCULATION=when_required
s3() { aws --endpoint-url http://127.0.0.1:19000 s3 "$@"; }
idx="s3://$MINIO_BUCKET/publish/index/$(printf %s "$SBX_IMAGE"|sha256sum|cut -d' ' -f1).json"
s3 cp "$idx" "$WORK/index.json" --only-show-errors
ref=$(jq -r '.manifestRef' "$WORK/index.json")
echo "Published manifest: $ref"
test "$ref" = "s3://$MINIO_BUCKET/publish/$(sha256sum "$manifest"|cut -c1-16)/manifest.json"
jq '.machine.vcpuCount=2' "$manifest" >"$WORK/wrong.json"
s3 cp "$WORK/wrong.json" "$ref" --only-show-errors
jq --arg sum "$(sha256sum "$WORK/wrong.json"|cut -d' ' -f1)" '.artifactDigest=$sum' "$WORK/index.json" > "$WORK/wrong-index.json"
s3 cp "$WORK/wrong-index.json" "$idx" --only-show-errors
if (assert_publish_layout) >"$WORK/reject.log" 2>&1; then echo 'unexpected vcpu mismatch pass';exit 1;fi
grep -F 'manifest.machine.vcpuCount != 1' "$WORK/reject.log"
s3 cp "$manifest" "$ref" --only-show-errors
s3 cp "$WORK/index.json" "$idx" --only-show-errors
assert_publish_layout
echo "Valid index and manifest accepted after restoring the original objects"
