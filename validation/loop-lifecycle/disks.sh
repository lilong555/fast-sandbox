#!/usr/bin/env bash
set -euEo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_ACTIONS" = true
unset GITHUB_TOKEN GH_TOKEN
checks="$GITHUB_WORKSPACE/validation/loop-lifecycle"
cd "$GITHUB_WORKSPACE/osb"
test "$(git rev-parse HEAD)" = "$(jq -r .base "$checks/refs.json")"
git apply --index "$checks/4357.diff"
test "$(git write-tree)" = "$(jq -r .loop_tree "$checks/refs.json")"
echo "LOOP_ONLY $(git write-tree)"
git apply --index "$GITHUB_WORKSPACE/validation/checkpoint-handoff/dart-origin.diff"
test "$(git write-tree)" = "$(jq -r .joint "$checks/refs.json")"
echo "LOOP_COMBINED $(git write-tree)"
git diff --cached --check
if ! command -v mkfs.xfs; then
  sudo apt-get -qq -o Acquire::Retries=3 update
  sudo apt-get -qq install -y xfsprogs
fi
if ! grep -qw xfs /proc/filesystems; then sudo modprobe xfs || grep -q xfs /proc/filesystems; fi
root=$(mktemp -d "$RUNNER_TEMP/fsb-owned.XXXXXXXX")
test -n "$root"
export WORK="$root/work" XFS_LOOP_FILE="$root/work/fast-sandbox.img" XFS_MOUNT_POINT="$root/disk"
export XFS_SIZE=2G XFS_MIN_FREE_GIB=1 XFS_STATEROOT=1
mkdir -p "$WORK" "$XFS_MOUNT_POINT"
source scripts/fast-sandbox-env/integration-env.sh
test "$XFS_MOUNT_POINT" = "$root/disk"
test "$XFS_LOOP_FILE" = "$root/work/fast-sandbox.img"
file="$root/resident.xfs"
target="$root/resident"
cleanup_fixture() {
    for t in "$root/disk" "$root/resident"; do
        if mountpoint -q "$t"; then sudo umount "$t" || true; fi
    done
    for f in "$root/work/fast-sandbox.img" "$root/resident.xfs" "$root/invalid"; do
        if test -f "$f"; then
            while read -r device; do
                if [[ "$device" =~ ^/dev/loop[0-9]+$ ]]; then sudo losetup -d "$device" || true; fi
            done < <(sudo losetup -j "$f" -n -O NAME)
        fi
    done
}
trap cleanup_fixture EXIT
sample_mount() {
    local action="$1" point="$2" expected="$3" mode="$4" device dio
    device="$(findmnt -no SOURCE "$point")"
    [[ "$device" =~ ^/dev/loop[0-9]+$ ]]
    test "$(findmnt -no FSTYPE "$point")" = xfs
    test "$(sudo losetup -j "$expected" -n -O NAME)" = "$device"
    dio=$(cat "/sys/class/block/${device#/dev/}/loop/dio")
    echo "MOUNT $action $device dio=$dio"
    test "$dio" = "$mode"
    sudo sh -c 'printf "marker" > "$1/test-src" && cp --reflink=always "$1/test-src" "$1/test-copy" && cmp "$1/test-src" "$1/test-copy" && rm "$1/test-src" "$1/test-copy"' sh "$point"
}
no_attachment() {
    local phase="$1"
    for n in {1..40}; do
      if ! sudo losetup --list -n -O BACK-FILE | grep -F -- "$root/" > /dev/null; then
        echo "NO_LOOP $phase"
        return 0
      fi
      sleep 0.1
    done
    echo "owned loop remained after $phase"
    return 1
}
test ! -e "$XFS_LOOP_FILE"
stateroot_xfs_up
sample_mount fresh "$XFS_MOUNT_POINT" "$XFS_LOOP_FILE" 1
orig=$(findmnt -no SOURCE "$XFS_MOUNT_POINT")
stateroot_xfs_up
test "$(findmnt -no SOURCE "$XFS_MOUNT_POINT")" = "$orig"
sample_mount reuse "$XFS_MOUNT_POINT" "$XFS_LOOP_FILE" 1
stateroot_xfs_down
no_attachment fresh
test ! -e "$XFS_LOOP_FILE"
truncate -s 2G "$XFS_LOOP_FILE"
sudo mkfs.xfs -f "$XFS_LOOP_FILE" >/dev/null
sudo mount -o loop,noatime "$XFS_LOOP_FILE" "$XFS_MOUNT_POINT"
sample_mount legacy "$XFS_MOUNT_POINT" "$XFS_LOOP_FILE" 0
echo "transition" | sudo tee "$XFS_MOUNT_POINT/existing" >/dev/null
stateroot_xfs_up
sample_mount upgrade "$XFS_MOUNT_POINT" "$XFS_LOOP_FILE" 1
test "$(cat "$XFS_MOUNT_POINT/existing")" = transition
echo "EXISTING_MARKER ok"
rm "$XFS_LOOP_FILE"
stateroot_xfs_down
no_attachment unlinked
test ! -e "$XFS_LOOP_FILE"
stateroot_xfs_up
XFS_MIN_FREE_GIB=4 stateroot_xfs_up
sample_mount recreate "$XFS_MOUNT_POINT" "$XFS_LOOP_FILE" 1
stateroot_xfs_down
no_attachment recreate
truncate -s 384M "$root/invalid"
if (stateroot_xfs_mount_loop "$root/invalid"); then exit 3; fi
! mountpoint -q "$XFS_MOUNT_POINT" || exit 5
no_attachment invalid
sudo bash scripts/fast-sandbox-state-root-setup.sh 11G "$target" "$file" > "$root/printed"
sample_mount standalone "$target" "$file" 1
sudo sh -c 'echo durable > "$1/marker"' sh "$target"
unit=fast-sandbox-state-root-loop.service
sed -n '/^\[Unit\]$/,/^WantedBy=local-fs.target$/p' "$root/printed" > "$root/$unit"
grep -Fqx "RequiresMountsFor=$file" "$root/$unit"
grep -Fqx "ExecStart=$(sudo sh -c 'command -v losetup') --direct-io=on --find --show $file" "$root/$unit"
systemd-analyze verify "$root/$unit"
grep -F "$file $target xfs loop,noatime,x-systemd.requires=$unit 0 0" "$root/printed" >"$root/fstab"
test "$(wc -l < "$root/fstab")" = 1
sudo umount "$target"
sudo losetup -d "$(sudo losetup -j "$file" -n -O NAME)"
no_attachment standalone
for n in 1 2; do
    dev=$(sudo losetup --direct-io=on --find --show "$file")
    sudo mount -T "$root/fstab" "$target"
    sample_mount "reattach-$n" "$target" "$file" 1
    test "$dev" = "$(findmnt -no SOURCE "$target")"
    test "$(sudo cat "$target/marker")" = durable
    sudo umount "$target"
    sudo losetup -d "$dev"
    no_attachment "reattach-$n"
done
sudo rm -f "$file"
echo "PERSISTENCE_OK"
