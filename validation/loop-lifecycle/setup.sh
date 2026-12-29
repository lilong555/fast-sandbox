#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 ]]
test -c /dev/kvm; test -c /dev/net/tun
unset GH_TOKEN GITHUB_TOKEN
export W="$RUNNER_TEMP/round" E="$RUNNER_TEMP/evidence"
export WORK="$W/stack" KIND_SINGLE=0 XFS_SIZE=72G MAX_SANDBOXES_PER_POD=1 WARM_IMAGES=1 OCI_STACK=0
export KIND_CLUSTER=native-handoff FSB_GOPROXY=https://proxy.golang.org,direct
export FSB_DIR="$WORK/fast-sandbox" KUBECONFIG="$W/kubeconfig"
export EGRESS_IMAGE=opensandbox/egress:probe
export NATIVE_API_KEY="$(openssl rand -hex 24)" RUSTFS_AK="$(openssl rand -hex 10)" RUSTFS_SK="$(openssl rand -hex 24)"
export OSB="$W/osb" SOURCE_ARCHIVE="$W/source.tar"
export START="$OSB/scripts/fast-sandbox-env/integration-env.sh"
export FIX="$PWD/dart-origin.diff" STEPS="$PWD"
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
for attempt in 1 2 3; do git -C "$OSB" fetch -q --no-tags --depth 1 origin ebd63bef2f00903a5fb2655578b23d601ed850b8 && break; done
git -C "$OSB" checkout --detach -q FETCH_HEAD
git -C "$OSB" rev-parse HEAD |tee "$E/opensandbox"
grep -Fx "commit: 6da66ee817b92520bd458900feaae77d25fc852e" "$OSB/manifests/third-party/fast-sandbox.commit"
git -C "$OSB" show HEAD:scripts/fast-sandbox-env/integration-env.sh >"$W/before.sh"
git -C "$OSB" apply --index "$FIX"
test "$(git -C "$OSB" write-tree)" = 95a0fbf69930ab83bb09e145ba33a7a4d9991143
git -C "$OSB" apply --index "$PWD/../loop-lifecycle/4357.diff"
git -C "$OSB" diff --cached --check
git -C "$OSB" diff --cached --stat
git -C "$OSB" write-tree | tee "$E/tested-tree"
test "$(cat "$E/tested-tree")" = 9a013def3712a7a89733972f0c17bec768d1e0b2
python3 -B -m unittest discover -s "$OSB/scripts/fast-sandbox-env/tests" -p test_latency_evidence.py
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
test "$(cat "$E/fast-sandbox")" = 6da66ee817b92520bd458900feaae77d25fc852e
df -h / /var/lib/fast-sandbox
kubectl -n opensandbox-dataplane get sandboxpool -o custom-columns=NAME:.metadata.name,MAX:.spec.maxSandboxesPerPod
kubectl -n opensandbox-dataplane get sandboxtemplate -o custom-columns=NAME:.metadata.name,STATUS:.status.phase
test "$(kubectl -n opensandbox-dataplane get sandboxpool -o json|jq -r '.items[0].spec.maxSandboxesPerPod')" = "1"
test "$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '.items | length')" = "2"
limit="$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '.items[0].spec.containers[]|select(.name=="fastlet")|.resources.limits.memory')"
echo "Fastlet: $limit"
test "$limit" = 4608Mi
test "$(kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json|jq -r '[.items[].spec.nodeName]|unique|length')" = "2"
kubectl get nodes
grep -E 'warmImages Ready|p2p evidence|P2P evidence' "$W/start.log" |tee "$E/bootstrap.txt"
grep -Eq 'P2P evidence .*peer=[1-9][0-9]+ bytes, nodes=2' "$E/bootstrap.txt"
touch "$W/ready"

loopdev=$(findmnt -no SOURCE /var/lib/fast-sandbox)
test "$loopdev" = "$(sudo losetup -j "$WORK/fast-sandbox.img" -n -O NAME)"
echo "$loopdev" > "$E/loop.dev"
dio=$(cat "/sys/class/block/${loopdev#/dev/}/loop/dio")
echo "FASTLET_DISK $loopdev dio=$dio"
test "$dio" = 1
kubectl -n opensandbox-dataplane get pods -l app=sandbox-fastlet -o json | jq -ec '[.items[]|.metadata.uid] | sort' > "$E/fastlets.begin"
