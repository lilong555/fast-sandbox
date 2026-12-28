#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]
test -c /dev/kvm; test -c /dev/net/tun
unset GH_TOKEN GITHUB_TOKEN
export W="$RUNNER_TEMP/round" E="$RUNNER_TEMP/evidence"
export WORK="$W/stack" KIND_SINGLE=1 MAX_SANDBOXES_PER_POD=1 WARM_IMAGES=1 OCI_STACK=0
export KIND_CLUSTER=native-latency FSB_GOPROXY=https://proxy.golang.org,direct
export FSB_DIR="$WORK/fast-sandbox" KUBECONFIG="$W/kubeconfig"
export EGRESS_IMAGE=opensandbox/egress:probe
export NATIVE_API_KEY="$(openssl rand -hex 24)" RUSTFS_AK="$(openssl rand -hex 10)" RUSTFS_SK="$(openssl rand -hex 24)"
export OSB="$W/osb" SOURCE_ARCHIVE="$W/source.tar"
export START="$OSB/scripts/fast-sandbox-env/integration-env.sh"
export FIX="$PWD/timing.diff" STEPS="$PWD"
export OSB_BIN="$W/venv/bin/osb"
export SBX_IMAGE=opensandbox/fsb-sandbox-golden:latest
mkdir -p "$E" "$WORK" "$OSB"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
printf 'Cluster %s\n' "$KIND_CLUSTER"
go version; df -h /; free -h
if ! command -v mkfs.xfs; then sudo apt-get -qq -o Acquire::Retries=3 update; sudo apt-get -qq install -y xfsprogs;fi
if ! grep -qw xfs /proc/filesystems; then sudo modprobe xfs || grep -q xfs /proc/filesystems;fi
git init -q "$OSB"
git -C "$OSB" remote add origin https://github.com/opensandbox-group/OpenSandbox.git
git -C "$OSB" fetch -q --no-tags --depth 1 origin 597d80c7199a19789ce1f26f412508f9769db173
git -C "$OSB" checkout --detach -q FETCH_HEAD
git -C "$OSB" rev-parse HEAD |tee "$E/opensandbox"
grep -Fx "commit: e0ff7e48eb6f3c74d634d26641acaece7da74563" "$OSB/manifests/third-party/fast-sandbox.commit"
git -C "$OSB" apply --check "$FIX"
git -C "$OSB" apply --index "$FIX"
git -C "$OSB" diff --cached --check
tree=$(git -C "$OSB" write-tree)
echo "TIMING_TREE $tree"
test "$tree" = 98fac6ecfdc855ae38173654e19ab3a99248b5fa
python3 -m unittest discover -s "$OSB/scripts/fast-sandbox-env/tests" -p test_latency_evidence.py
git -C "$OSB" apply --index -R "$FIX"
uv venv --python 3.12 "$W/venv"
SETUPTOOLS_SCM_PRETEND_VERSION_FOR_OPENSANDBOX=1.3.1 uv pip install --python "$W/venv/bin/python" "$OSB/cli" "$OSB/sdks/sandbox/python"
"$OSB_BIN" --version
docker pull --quiet opensandbox/execd:latest
export EXECD="$(docker image inspect opensandbox/execd:latest --format '{{index .RepoDigests 0}}')"
echo "execd=$EXECD" |tee "$E/execd"
(
 umask 077
 declare -p WORK W E NATIVE_API_KEY RUSTFS_AK RUSTFS_SK OSB KIND_CLUSTER KUBECONFIG EGRESS_IMAGE FSB_DIR KIND_SINGLE OCI_STACK WARM_IMAGES MAX_SANDBOXES_PER_POD START FIX STEPS OSB_BIN SBX_IMAGE EXECD
) >"$W/env"
docker build -q -f "$OSB/scripts/fast-sandbox-env/Dockerfile.sandbox-test-image" --build-arg "EXECD_IMAGE=$EXECD" -t "$SBX_IMAGE" "$OSB" |tee "$E/guest"
docker save -o "$SOURCE_ARCHIVE" "$SBX_IMAGE"
python3 assemble.py
bash -n "$START"
bash "$START" up >"$W/start.log" 2>&1 || {
  grep -Eiv 'token|secret|bearer|api.key|accesskey|password|authorization' "$W/start.log" |tail -45|cut -c1-275
  exit 1
}
git -C "$FSB_DIR" rev-parse HEAD |tee "$E/fast-sandbox"
test "$(cat "$E/fast-sandbox")" = e0ff7e48eb6f3c74d634d26641acaece7da74563
df -h / /var/lib/fast-sandbox
kubectl -n opensandbox-dataplane get sandboxpool -o custom-columns=NAME:.metadata.name,MAX:.spec.maxSandboxesPerPod
kubectl -n opensandbox-dataplane get sandboxtemplate -o custom-columns=NAME:.metadata.name,STATUS:.status.phase
test "$(kubectl -n opensandbox-dataplane get sandboxpool -o json|jq -r '.items[0].spec.maxSandboxesPerPod')" = "1"
test "$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '.items | length')" = "1"
limit="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '.items[0].spec.containers[]|select(.name=="fastlet")|.resources.limits.memory')"
echo "Fastlet: $limit"
test "$limit" = 4608Mi
test "$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '[.items[].spec.nodeName]|unique|length')" = "1"
kubectl get nodes
touch "$W/ready"
