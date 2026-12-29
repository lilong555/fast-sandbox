#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
root=$(mktemp -d "$RUNNER_TEMP/xfs-probe-XXXXXX")
volume="$root/mount"
backing="$root/xfs.img"
mkdir "$volume"
cleanup() {
  code=$?
  set -e
  if mountpoint -q "$volume"; then sudo umount "$volume"; fi
  if sudo losetup -j "$backing" | grep -q .; then
    sudo udevadm settle
    test -z "$(sudo losetup -j "$backing")"
  fi
  rm -f "$backing"
  rmdir "$volume" "$root"
  echo "XFS_CLEANUP status=$code"
  exit "$code"
}
trap cleanup EXIT
truncate -s 10G "$backing"
mkfs.xfs -m reflink=1 -b size=4096 "$backing"
sudo mount -t xfs -o loop,nosuid,nodev,noatime "$backing" "$volume"
sudo chown "$(id -u):$(id -g)" "$volume"
xfs_info "$volume" | tee "$RUNNER_TEMP/xfs-info"
grep -q 'reflink=1' "$RUNNER_TEMP/xfs-info"
test "$(stat -f -c '%T' "$volume")" = xfs
export REFLINK_TEST_DIR="$volume" TMPDIR="$volume"
"$@"
test -z "$(find "$volume" -maxdepth 1 -mindepth 1 -print -quit)"
