#!/usr/bin/env bash
set -euEo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_OS" = Linux
test "$RUNNER_ARCH" = X64
test -c /dev/kvm
checks="$GITHUB_WORKSPACE/validation/loop-lifecycle"
cd "$GITHUB_WORKSPACE/server"
test "$(git rev-parse HEAD)" = "$(jq -r .loop "$checks/refs.json")"
source_script="$PWD/scripts/fast-sandbox-state-root-setup.sh"
git rev-parse HEAD HEAD:scripts/fast-sandbox-state-root-setup.sh
sha256sum "$source_script"
tmp=$(mktemp -d "$RUNNER_TEMP/boot-owned.XXXXXXXX")
test -n "$tmp"
cd "$tmp"
mkdir root
trap 'if mountpoint -q "$tmp/root"; then sudo umount "$tmp/root"; fi' EXIT
sudo apt-get -qq -o Acquire::Retries=3 update
sudo apt-get -qq install -y --no-install-recommends debootstrap debian-archive-keyring qemu-system-x86 qemu-utils
test -r /usr/share/keyrings/debian-archive-keyring.gpg
test "$(df --output=avail -B1 "$tmp"|tail -1)" -gt 20000000000
kvm_group="$(stat --format=%G /dev/kvm)"
test "$kvm_group" = kvm
runner=(sudo setpriv --reuid="$(id -u)" --regid="$(stat -c %g /dev/kvm)" --clear-groups)
"${runner[@]}" test -w /dev/kvm
"${runner[@]}" timeout 5 qemu-system-x86_64 --version
for type in separate shared;do
    if test "$type" = separate;then
        truncate -s 6G base.img
        mkfs.ext4 -q -F -E lazy_itable_init=1,lazy_journal_init=1 base.img
        sudo mount -o loop base.img "$tmp/root"
        sudo debootstrap --arch=amd64 --variant=minbase --keyring=/usr/share/keyrings/debian-archive-keyring.gpg \
           --include=systemd-sysv,udev,util-linux,mount,zstd,linux-image-amd64,initramfs-tools,kmod,xfsprogs,coreutils,diffutils \
           bookworm "$tmp/root" https://deb.debian.org/debian >build.log 2>&1 || { tail -36 build.log; exit 2; }
        sudo install -m 0755 "$source_script" root/usr/local/bin/provision.sh
        sudo install -m 0755 "$checks/guest-boot.sh" root/usr/local/bin/guest-boot.sh
        echo opensandbox-kvm-state-root |sudo tee root/etc/probe-role >/dev/null
        echo 0 |sudo tee root/etc/probe-step >/dev/null
        echo 'opensandbox-test' |sudo tee root/etc/hostname >/dev/null
        echo 'loop' |sudo tee root/etc/modules-load.d/loop.conf >/dev/null
        echo 'virtio_blk' |sudo tee -a root/etc/initramfs-tools/modules >/dev/null
        echo 'virtio_pci' |sudo tee -a root/etc/initramfs-tools/modules >/dev/null
        sudo chroot root update-initramfs -u -k all
        sudo cp root/boot/vmlinuz-* kernel
        sudo cp root/boot/initrd.img-* initrd
        sudo chown "$(id -u)" kernel initrd
        cat <<'UNIT'| sudo tee root/etc/systemd/system/verify-disk.service >/dev/null
[Unit]
Description=Verify StateRoot in the offline test VM
After=local-fs.target systemd-modules-load.service
[Service]
Type=oneshot
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
ExecStart=/usr/local/bin/guest-boot.sh
[Install]
WantedBy=multi-user.target
UNIT
        sudo mkdir -p root/etc/systemd/system/multi-user.target.wants
        sudo ln -sf /dev/null root/etc/systemd/system/serial-getty@ttyS0.service
        sudo ln -s ../verify-disk.service root/etc/systemd/system/multi-user.target.wants/verify-disk.service
        sudo umount "$tmp/root"
    fi
    cp --sparse=always base.img system.img
    if test "$type" = shared; then
        truncate -s 34G system.img
        e2fsck -pf system.img || test "$?" = 1
        resize2fs system.img
    fi
    sudo mount -o loop system.img "$tmp/root"
    echo "$type" |sudo tee root/etc/probe-layout >/dev/null
    echo '/dev/vda / ext4 defaults 0 1' |sudo tee root/etc/fstab >/dev/null
    drives=()
    if test "$type" = separate;then
        truncate -s 32G var.img
        sudo mkfs.ext4 -q -F -E lazy_itable_init=1,lazy_journal_init=1 -d "$tmp/root/var" var.img
        echo '/dev/vdb /var ext4 defaults 0 2' |sudo tee -a root/etc/fstab >/dev/null
        drives=(-drive file=var.img,if=virtio,format=raw,cache=none)
    fi
    sudo umount "$tmp/root"
    echo "QEMU $type"
    result=0
    "${runner[@]}" timeout 300 qemu-system-x86_64 -enable-kvm -cpu host -m 2048 -smp 2 -nodefaults -display none -serial stdio -monitor none -nic none \
       -kernel kernel -initrd initrd -append "console=ttyS0 root=/dev/vda rw rootwait panic=1 probe.filesystem=stateroot systemd.show_status=0" \
       -drive file=system.img,if=virtio,format=raw,cache=none "${drives[@]}" > "$type.serial" 2>&1 || result=$?
    tr -d '\r' < "$type.serial" > "$type.log"
    grep -E 'BOOT |MOUNT_OK |BOOT_OK |PROBE_ERROR|XFS.*[Mm]ount|Ordering cycle' "$type.log" |tail -19 || true
    if ! grep -q "^BOOT_OK layout=$type n=2" "$type.log" || test "$result" != 0; then tail -60 "$type.log"; exit 1; fi
    test "$(grep -c "^MOUNT_OK layout=$type " "$type.log")" = 3
    test "$(grep "^MOUNT_OK layout=$type " "$type.log" |awk '{print $4}' |sort -u |wc -l)" = 3
    if grep -E 'Ordering cycle|PROBE_ERROR' "$type.log"; then exit 4; fi
    rm -f system.img var.img
done
echo "DISK_BOOT_CHECKS_OK"
