#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]
export E="$RUNNER_TEMP/cold-evidence" W="$RUNNER_TEMP/cold-work"
mkdir -p "$E" "$W"
test -c /dev/kvm
test -c /dev/net/tun
unset GH_TOKEN GITHUB_TOKEN
export GOTOOLCHAIN=go1.26.11
export PATH="$(go env GOROOT)/bin:$PATH"
export WORK="$W/stack" KIND_SINGLE=1 MAX_SANDBOXES_PER_POD=1 WARM_IMAGES=0 OCI_STACK=0
export KIND_CLUSTER=cold-probe FSB_GOPROXY=https://proxy.golang.org,direct
export FSB_DIR="$WORK/fast-sandbox" KUBECONFIG="$W/kubeconfig"
export EGRESS_IMAGE=opensandbox/egress:cold
export NATIVE_API_KEY="$(openssl rand -hex 24)" RUSTFS_AK="$(openssl rand -hex 10)" RUSTFS_SK="$(openssl rand -hex 24)"
export SHIM_API_KEY="$(openssl rand -hex 24)" SHIM_HMAC_KEY="$(openssl rand -hex 32)"
export OSB="$W/osb" SOURCE_ARCHIVE="$W/source.tar"
export START="$OSB/scripts/fast-sandbox-env/integration-env.sh"
(
  umask 077
  declare -p WORK W E NATIVE_API_KEY RUSTFS_AK RUSTFS_SK SHIM_API_KEY SHIM_HMAC_KEY \
    OSB KIND_CLUSTER KUBECONFIG EGRESS_IMAGE FSB_DIR KIND_SINGLE OCI_STACK WARM_IMAGES START
) > "$W/env"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK" "$SHIM_API_KEY" "$SHIM_HMAC_KEY"
do
  echo "::add-mask::$secret"
done
SHIM=91c7b25c344f1cf4f8f346437a393eb81854746c
SERVER=48b0ead2a0d2648ba22c877383e95a00c0b3648a
FSB=96e41031cb091d099ab6f15d4da5528835d065b0
SOURCE=crpi-m4ebzf3qn4yixelo.cn-hangzhou.personal.cr.aliyuncs.com/jianpingpei/envd-only@sha256:8b462814d1f3a867404540f765ab29b10b7e79d335319cf25d827ca525e6ac06
{
  echo "shim=$SHIM server=$SERVER fast_sandbox=$FSB"
  uname -srmo
  go version
  echo "max_sandboxes_per_pod=$MAX_SANDBOXES_PER_POD"
  nproc
  free -h
  docker version --format '{{.Server.Version}}'
  df -h "$RUNNER_TEMP"
} | tee "$E/versions.txt"
# Hosted ephemeral machine only. Make space for kind, the builder and two copies of the snapshot.
if [[ "${RUNNER_ENVIRONMENT:-}" == github-hosted || "${ImageOS:-}" == ubuntu24 ]]; then
sudo rm -rf /usr/local/lib/android /usr/share/dotnet /opt/ghc /usr/local/share/boost /opt/hostedtoolcache/CodeQL
fi
if ! command -v mkfs.xfs; then
  sudo apt-get -qq update
  sudo apt-get -qq install -y xfsprogs
fi
if ! grep -qw xfs /proc/filesystems; then sudo modprobe xfs || grep -q xfs /proc/filesystems; fi
python3 -m venv "$W/venv"
"$W/venv/bin/pip" install -q e2b==2.62.1
"$W/venv/bin/pip" freeze > "$E/packages.txt"
download_source() {
  mkdir -p "$3"
  curl -fsSL --retry 4 "https://codeload.github.com/$1/tar.gz/$2" -o "$3.tgz"
  tar -xzf "$3.tgz" --strip-components=1 -C "$3"
}
prepare_guest() {
  local digest cid
  if timeout 160 docker pull --platform linux/amd64 "$SOURCE"; then
    digest=101e86ad3841eb289c4332c58f8d756b6f3bd0e166a98554cb687b7290bf7347
    docker tag "$SOURCE" local/envd:probe
  else
    download_source e2b-dev/runtime f32ee8a2a50052f32e3632ceb451111a98dd5104 "$W/runtime"
    mkdir -p "$W/guest"
    GOWORK=off CGO_ENABLED=0 go build -C "$W/runtime/packages/envd" -mod=readonly -trimpath -buildvcs=false \
      -ldflags '-X=main.commitSHA=f32ee8a -s -w -buildid=' -o "$W/guest/envd" .
    digest=2d4afdd91fee4fbb5c2de528e7d3488fd3ad33a89fc85f32feda98a06459c5a5
    docker build -t local/envd:probe "$W/guest" -f - <<'DOCKER'
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends bash curl iproute2 procps ca-certificates && id ubuntu
COPY envd /usr/local/bin/envd
DOCKER
    SOURCE=local/envd:probe
  fi
  cid="$(docker create --entrypoint /usr/local/bin/envd local/envd:probe)"
  docker cp "$cid:/usr/local/bin/envd" "$W/envd"
  docker rm "$cid" >/dev/null
  echo "$digest  $W/envd" | sha256sum -c -
  echo "source=$SOURCE envd_sha256=$digest" | tee -a "$E/versions.txt"
  docker save -o "$SOURCE_ARCHIVE" local/envd:probe
  echo "$SOURCE" > "$W/source"
}
prepare_guest &
guest_pid=$!
download_source hpliStartAgain/OpenSandbox "$SHIM" "$OSB"
download_source jianpingpei/OpenSandbox "$SERVER" "$W/proto"
mv "$OSB/server" "$W/original-server"
mv "$W/proto/server" "$OSB/server"
grep -Fx "commit: $FSB" "$OSB/manifests/third-party/fast-sandbox.commit"
go build -C "$OSB/components/e2b-shim" -trimpath -o "$W/shim" .
sha256sum "$W/shim" >> "$E/versions.txt"
wait "$guest_pid"
export CASE_DIR="$PWD"
python3 native_build.py
bash -n "$START"
if [[ -f "$W/timed" ]]; then
  sha256sum "$W/timed" >> "$E/versions.txt"
fi
bash "$START" up > "$W/start.log" 2>&1 || {
    if [[ -s "$KUBECONFIG" ]]; then
      kubectl describe node | sed -n '/Non-terminated Pods:/,/Events:/p' | tail -35 || true
    fi
    grep -Eiv 'password|secret|token|api.key|bearer|accesskey|[[:alnum:]]{50,}' "$W/start.log" | tail -70 | cut -c1-390
    if [[ -d "$WORK/logs" ]]; then
        find "$WORK/logs" -name '*.log' -type f -exec grep -Eih 'failed|error|fatal|panic' {} + | grep -Eiv 'password|secret|token|api.key|bearer|accesskey|[[:alnum:]]{50,}' | tail -20 | cut -c1-360 || true
    fi
    exit 1
}
df -h "$RUNNER_TEMP"
docker image ls --no-trunc --format '{{.Repository}}:{{.Tag}} {{.ID}}' > "$E/images.txt"
test -f "$W/built"
kubectl describe node | sed -n '/Non-terminated Pods:/,/Events:/p' | tail -35
