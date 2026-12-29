#!/usr/bin/env bash
# Run only in a new network and mount namespace on an ephemeral runner.
set -euo pipefail
test "$(readlink /proc/self/ns/net)" != "$(readlink /proc/1/ns/net)"
test "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)"
test -z "$(ip link show | grep -E '^[[:digit:]]+:' | grep -v ': lo:' || true)"
test "$1" -gt 0
test "$2" -gt 0
test -d "$3"
test -x "$4"
test -x "$5"
ip link set lo up
ip addr add 93.184.216.34/32 dev lo
ip addr add 93.184.216.35/32 dev lo
test -z "$(ip route show default)"
sysctl -q -w net.ipv4.ip_unprivileged_port_start=0
mount --bind "$3/dns" /etc/resolv.conf
mount -o remount,bind,ro /etc/resolv.conf
test "$(head -1 /etc/resolv.conf)" = 'nameserver 127.0.0.1'
exec setpriv --reuid="$1" --regid="$2" --clear-groups --no-new-privs env -i \
    TMPDIR="$3" HOME="$3" PATH=/usr/bin:/bin BUN_BIN="$5" BUN_SCRIPT="$6" CASE="$7" BUN_TEST_NET=isolated \
    "$4" bun_client_reconnects --nocapture --test-threads 1
