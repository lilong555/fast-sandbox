#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -c /dev/kvm
test "$CUBE_RELEASE" = v0.9.1
unset GH_TOKEN GITHUB_TOKEN
lscpu | grep -E "Vendor ID:|Model name:"
( cd "$RUNNER_TEMP/master" && sha256sum -c master.sha256 )
root=/usr/local/services/cubetoolbox
bin="$root/CubeMaster/bin/cubemaster"
unit=cube-sandbox-cubemaster.service
test "$(sudo readlink -f "$bin")" = "$bin"
test "$(sudo readlink -f "/proc/$(systemctl show -p MainPID --value "$unit")/exe")" = "$bin"
cli=$(command -v cubecli || sudo find /usr/local/services -name cubecli -type f -print -quit)
test -x "$cli"
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
sudo systemctl is-active "$unit"
sudo cp -p "$bin" "$RUNNER_TEMP/master/old"
sudo sha256sum "$bin"
for k in 1 2 3; do test ! -e "/etc/systemd/system/sandbox-test-master-$k.service"; done
stop_extra() {
    for k in 1 2 3; do
        if test -e "/etc/systemd/system/sandbox-test-master-$k.service"; then
            sudo systemctl stop "sandbox-test-master-$k.service" || true
            sudo rm -f "/etc/systemd/system/sandbox-test-master-$k.service" "$root/CubeMaster/test-$k.yaml"
        fi
    done
    sudo systemctl daemon-reload
}
restore() {
    stop_extra
    sudo systemctl stop "$unit"
    sudo install -m 0755 "$RUNNER_TEMP/master/old" "$bin"
    sudo systemctl start "$unit"
    sudo cmp "$RUNNER_TEMP/master/old" "$bin"
    sudo systemctl is-active "$unit"
    curl --retry 30 --retry-delay 1 --retry-connrefused -fsS "http://127.0.0.1:8089/notify/health" -o /dev/null
    echo MASTER_RESTORED
}
diagnostic() {
    for u in "$unit" sandbox-test-master-{1,2,3}; do
        sudo journalctl --no-pager -n 120 -u "$u" 2>/dev/null |
            grep -iE 'error|fail|missing|not found|panic|refused|database|schema|unknown field|migrat' |
            grep -viE 'auth|pass|mysql:|redis:|key|secret|token|bearer|credential|dsn|[a-zA-Z0-9]{45}' |tail -5|cut -c1-220 || true
    done
}
trap restore EXIT
trap diagnostic ERR
sudo systemctl stop "$unit"
sudo install -m 0755 "$RUNNER_TEMP/master/cubemaster" "$bin"
sudo systemctl start "$unit"
sudo systemctl is-active "$unit"
curl --retry 30 --retry-delay 1 --retry-connrefused -fsS "http://127.0.0.1:8089/notify/health" -o /dev/null
sudo cmp "$bin" "/proc/$(systemctl show -p MainPID --value "$unit")/exe"
sudo sha256sum "$bin"
echo PRIMARY_RUNNING
sudo python3 - <<'PY'
from pathlib import Path
import re
import os
root=Path('/usr/local/services/cubetoolbox')
conf=(root/'CubeMaster/conf.yaml').read_text()
assert re.search(r'(?m)^  http_port:\s*8089\b',conf)
for i in (1,2,3):
    port=18089+i
    mod=re.sub(r'(?m)^  http_port:.*$','  http_port: '+str(port),conf)
    mod=re.sub(r'(?m)^  http_bind:.*\n','',mod)
    mod,count=re.subn(r'(?m)^common:[ \t]*$',"common:\n  http_bind: 127.0.0.1",mod)
    assert count==1 and mod.count("  http_bind: 127.0.0.1")==1
    assert f"  http_port: {port}" in mod
    mod=re.sub(r'(?m)^  master_addr:.*$','  master_addr: "http://127.0.0.1:'+str(port)+'"',mod)
    mod=re.sub(r'(?m)^  path:.*CubeMaster.*$','  path: "/data/log/CubeMasterProbe'+str(i)+'"',mod)
    path=root/f'CubeMaster/test-{i}.yaml'
    assert not path.exists()
    with os.fdopen(os.open(path, os.O_CREAT|os.O_WRONLY|os.O_EXCL, 0o600), "w") as fp:
        fp.write(mod)
    service=Path(f'/etc/systemd/system/sandbox-test-master-{i}.service')
    assert not service.exists()
    service.write_text(f"""[Unit]
Description=Isolated CubeMaster test {i}
After=cube-sandbox-cubemaster.service
[Service]
Type=simple
User=root
WorkingDirectory={root}
EnvironmentFile=-{root}/.one-click.env
Environment=CUBEMASTER_ROOTFS_ARTIFACT_STORE_DIR=/data/CubeMaster/storage
Environment=CUBE_MASTER_CONFIG_PATH={path}
Environment=CUBE_TEMPLATE_CENTER_ADDR=http://127.0.0.1:8090
ExecStart={root}/CubeMaster/bin/cubemaster
TimeoutStopSec=40s
Restart=no
""")
PY
sudo systemctl daemon-reload
for k in 1 2 3; do
    u=sandbox-test-master-$k.service
    sudo systemctl start "$u"
    curl -fsS --retry 35 --retry-delay 1 --retry-connrefused "http://127.0.0.1:$((18089+k))/notify/health" -o /dev/null
    sudo systemctl is-active "$u"
    test "$(sudo ss -H -lnt "sport = :$((18089+k))" | awk '{print $4}')" = "127.0.0.1:$((18089+k))"
    sudo cmp "$bin" "/proc/$(systemctl show -p MainPID --value "$u")/exe"
done
echo FOUR_IDENTICAL_BINARY_PROCESSES
cd "$GITHUB_WORKSPACE/validation/cube-version"
echo "bbf99c001e202261a1ba19d86d89544fa0b3bf58f9cf733eb92581de8b7d8b27  $RUNNER_TEMP/master/cubemaster" | sha256sum -c -
python3 ../master-kvm/prepare.py
bash run.sh
test -z "$(sudo "$cli" containerd-ctr containers list -q)"
for u in "$unit" sandbox-test-master-{1,2,3}.service; do
    sudo systemctl is-active "$u"
    test "$(systemctl show -p NRestarts --value "$u")" = 0
done
trap - ERR EXIT
restore
