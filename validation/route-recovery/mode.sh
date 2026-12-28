#!/bin/bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
test "$GITHUB_ACTIONS" = true && test "$KIND_CLUSTER" = native-latency && test -f "$W/ready"
test -z "$(kubectl -n opensandbox-dataplane get sandboxes.sandbox.fast.io -o name)"
mount=/var/lib/fast-sandbox
test "$(findmnt -n -o FSTYPE "$mount")" = xfs
device=$(findmnt -n -o SOURCE "$mount")
[[ "$device" =~ ^/dev/loop[0-9]+$ ]]
file=$(sudo losetup --raw --noheadings -O BACK-FILE "$device")
test "$(realpath "$file")" = "$(realpath "$WORK/fast-sandbox.img")"
sync -f "$mount"
sudo losetup --direct-io="$1" "$device"
sudo losetup -O NAME,DIO,LOG-SEC "$device"
case "$1" in
 on) test "$(sudo losetup --raw --noheadings -O DIO "$device")" = 1 ;;
 off) test "$(sudo losetup --raw --noheadings -O DIO "$device")" = 0 ;;
esac
