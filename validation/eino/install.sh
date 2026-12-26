#!/bin/bash
set -euo pipefail
df -h /
test -c /dev/kvm
sudo apt-get update -qq
sudo apt-get install -qq -y xfsprogs btrfs-progs qemu-utils iproute2 iptables libvirt-clients mkcert jq dnsutils
sudo mkdir -p /data/cubelet
truncate -s 70G "$RUNNER_TEMP/cube.xfs"
sudo mkfs.xfs -q -m reflink=1 "$RUNNER_TEMP/cube.xfs"
sudo mount -o loop,prjquota "$RUNNER_TEMP/cube.xfs" /data/cubelet
sudo mount -t bpf bpf /sys/fs/bpf 2>/dev/null || mountpoint /sys/fs/bpf
cd "$RUNNER_TEMP"
curl -sfL --retry 3 -o cube.tgz https://github.com/TencentCloud/CubeSandbox/releases/download/v0.9.1/cube-sandbox-one-click-v0.9.1-amd64.tar.gz
echo "930c24977cd4e14b18a194b81386dc4b8cb606c3546bad41132201d77733a05a  cube.tgz" | sha256sum -c -
mkdir install
tar -xzf cube.tgz --strip-components=1 -C install
cd install
sudo python3 - <<'PY'
import os, pathlib, secrets
d=pathlib.Path('/etc/cubesandbox/lifecycle')
d.mkdir(parents=True,mode=0o700)
os.umask(0o077)
admin='CUBE_PROXY_ADMIN_TOKEN='+secrets.token_hex(32)+'\n'
(d/'cubemaster.env').write_text(admin)
(d/'cube-proxy.env').write_text(admin+'CUBE_IDLE_MASTER_ADDR=127.0.0.1:8089\n')
PY
for proxy in ghcr.io/tencentcloud/cube-proxy:v0.9.1 cube-sandbox-int.tencentcloudcr.com/cube-sandbox/cube-proxy:v0.9.1 ghcr.io/tencentcloud/cube-proxy:v0.9.1-amd64; do
  if docker pull -q "$proxy"; then
    break
  fi
done
docker image inspect --format '{{.Id}}' "$proxy"
cat > .env <<EOF
CUBE_SANDBOX_CUBE_PROXY_IMAGE=$proxy
ONE_CLICK_ENABLE_CUBESTOR=0
ONE_CLICK_ENABLE_JFS=0
ONE_CLICK_ENABLE_OBSERVABILITY=0
ONE_CLICK_ASSUME_YES=1
CUBE_SANDBOX_MYSQL_IMAGE=mysql:8.0
CUBE_SANDBOX_REDIS_IMAGE=redis:7-alpine
CUBE_SANDBOX_MINIO_ENABLED=0
CUBE_ARTIFACT_STORE_BACKEND=fs
CUBE_OPS_STORE_BACKEND=fs
CUBE_PROXY_COREDNS_IMAGE=coredns/coredns:1.14.2
WEB_UI_ENABLE=0
CUBE_PVM_ENABLE=0
EOF
inspect() {
  sudo systemctl list-units --no-pager 'cube-sandbox-*' --all
  sudo systemctl list-jobs --no-pager
  for unit in cubemaster cubelet cubeops cube-api cube-templatecenter cube-proxy mysql minio cube-egress; do
    sudo journalctl --no-pager -u "cube-sandbox-$unit" -n 18 | grep -Ei 'error|failed|timeout|refused|denied|unavailable|permission|exit|crash|unable|conflict|bad|panic|missing|listen|not found|404|restart|could not' | grep -Eiv '(token|password|secret|key|bearer|authorization|DSN|credential|[[:alnum:]]{33,})' | cut -c1-260 || true
  done
}
sudo timeout 230 bash install.sh > "$RUNNER_TEMP/install.log" 2>&1 || {
  tail -90 "$RUNNER_TEMP/install.log" | grep -Eiv '(token|password|secret|key[=: ]|Bearer|DSN|curl.+-H)' | cut -c1-340
  inspect
  exit 1
}
sudo systemctl list-units --type=service --state=running --no-pager | grep -i cube
df -h / /data/cubelet
