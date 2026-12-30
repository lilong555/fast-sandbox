#!/usr/bin/env bash
set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test -c /dev/kvm
unset GH_TOKEN GITHUB_TOKEN
d="$GITHUB_WORKSPACE/validation/cube-topology"
v="$GITHUB_WORKSPACE/validation/cube-overlay"
cd "$RUNNER_TEMP/tools"
cmp checksums "$d/tools.sha256"
sha256sum -c "$d/tools.sha256"
chmod 0755 vmm-stock vmm-candidate
cd "$GITHUB_WORKSPACE"
bash "$d/count.sh" | tee "$RUNNER_TEMP/details"
sed -n 's/^TOPOLOGY //p' "$RUNNER_TEMP/details" >"$RUNNER_TEMP/shape.json"
jq -e '.configured>0 and .adjusted>0' "$RUNNER_TEMP/shape.json"
sudo apt-get update -qq -o Acquire::Retries=2
sudo apt-get install -y -qq --no-install-recommends xfsprogs libseccomp2 libcap-ng0
cd "$RUNNER_TEMP"
curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' -o vmlinux "$(jq -r '.kernel.url' "$v/refs.json")"
echo "$(jq -r '.kernel.digest | sub("^sha256:";"")' "$v/refs.json")  vmlinux" | sha256sum -c -
sed '/for tick :=/a\        fmt.Printf("GUEST_CPUS %d\\n", runtime.NumCPU())' "$v/init.go" >init.go
grep -F 'GUEST_CPUS' init.go
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags '-s -w' -o init init.go
python3 "$v/ramfs.py"
sha256sum init ramfs.cpio
export TMPDIR="$RUNNER_TEMP"
bash "$v/volume.sh" bash "$d/vm-user.sh"
test -z "$(pgrep -x 'vmm-(stock|candidate)' || true)"
echo NO_LIVE_VMM
