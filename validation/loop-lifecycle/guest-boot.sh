#!/usr/bin/env bash
# Runs only inside a disposable, offline QEMU guest.
set -euEo pipefail
test "$(cat /etc/probe-role)" = opensandbox-kvm-state-root
test "$(findmnt -no SOURCE /)" = /dev/vda
grep -qw 'probe.filesystem=stateroot' /proc/cmdline
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
n=$(cat /etc/probe-step)
layout=$(cat /etc/probe-layout)
boot=$(cat /proc/sys/kernel/random/boot_id)
target=/var/lib/fast-sandbox/firecracker
file=/var/lib/fast-sandbox/state-root.xfs
unit=fast-sandbox-state-root-loop.service
mnt=$(systemd-escape -p --suffix=mount "$target")
failure() {
    set +e
    echo "PROBE_ERROR layout=$layout n=$n line=$1 boot=$boot"
    systemctl --no-pager --failed
    journalctl -b --no-pager -u "$unit" -u "$mnt" -u var.mount |tail -45
    journalctl -b --no-pager |grep -Ei 'cycle|ordering|dependency|loop|xfs'|tail -25
    cat /etc/fstab
    losetup --list
    sync
    systemctl --no-block poweroff
    exit 1
}
trap 'failure "$LINENO"' ERR
if test "$layout" = separate; then
    test "$(findmnt -no SOURCE -T /var)" = /dev/vdb
    systemctl is-active --quiet var.mount
else
    test "$(findmnt -no SOURCE -T /var)" = /dev/vda
fi
echo "BOOT layout=$layout n=$n boot=$boot root=$(findmnt -no SOURCE -T /) var=$(findmnt -no SOURCE -T /var)"
if test "$n" = 0; then
    test ! -f "$file"
    modprobe loop
    bash /usr/local/bin/provision.sh 11G "$target" "$file" > /etc/probe-output
    sed -n '/^\[Unit\]$/,/^WantedBy=local-fs.target$/p' /etc/probe-output >/etc/systemd/system/"$unit"
    grep -Fx "$file $target xfs loop,noatime,x-systemd.requires=$unit 0 0" /etc/probe-output >>/etc/fstab
    grep -Fx "RequiresMountsFor=$file" /etc/systemd/system/"$unit"
    systemctl daemon-reload
    systemctl enable "$unit"
    test "$(stat -c%s "$file")" = 11811160064
    head -c 262144 /dev/urandom > "$target/probe.data"
    sha256sum "$target/probe.data" > /etc/probe.digest
else
    systemctl is-active --quiet "$unit"
    systemctl is-active --quiet "$mnt"
    systemctl show -p After --value "$mnt" |tr ' ' '\n'|grep -Fx "$unit"
    if [[ "$layout" == separate ]]; then
        systemctl show -p After --value "$unit" |tr ' ' '\n'|grep -Fx var.mount
    fi
fi
dev=$(findmnt -no SOURCE "$target")
[[ "$dev" =~ ^/dev/loop[0-9]+$ ]]
test "$(findmnt -no FSTYPE "$target")" = xfs
test "$(losetup -j "$file" -n -O NAME)" = "$dev"
test "$(cat "/sys/class/block/${dev#/dev/}/loop/dio")" = 1
sha256sum -c /etc/probe.digest
cp --reflink=always "$target/probe.data" "$target/clone-$n"
cmp "$target/probe.data" "$target/clone-$n"
if (( n > 0 )); then cmp "$target/probe.data" "$target/clone-$((n-1))"; fi
echo "MOUNT_OK layout=$layout n=$n boot=$boot device=$dev dio=1 attached=1 marker=ok reflink=ok"
if (( n < 2 )); then
    echo $((n+1)) > /etc/probe-step
    sync
    systemctl --no-block reboot
else
    echo "BOOT_OK layout=$layout n=$n boot=$boot"
    sync
    systemctl --no-block poweroff
fi
