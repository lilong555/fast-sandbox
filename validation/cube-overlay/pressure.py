"""Use guest writes to move a real pause image across the two fallback thresholds."""

import hashlib
import os
import re
import struct
import tempfile
from pathlib import Path

from guest import (
    MIB,
    QUARTER,
    SERIAL,
    SIZE,
    SOCKET,
    TEMP,
    api,
    branch,
    check_serial,
    clone,
    emit,
    image_digest,
    records,
    release,
    resident,
    restore,
    runner,
    snapshot,
    wait_guest,
)


def expected(token, n):
    h = hashlib.sha256()
    for index in range(n):
        h.update(struct.pack("<QQ", int(token, 16), index + 1) * (MIB // 16))
    return h.hexdigest()


def witness(token, n, digest, prior, minimum):
    seq = records()
    last = check_serial(seq, token, prior, False)
    levels = re.findall(
        r"PAYLOAD (\d+) (\d+) ([0-9a-f]{64}) END", SERIAL.read_text(errors="replace")
    )
    for size, tick, value in levels:
        assert int(size) == n and value == digest, (size, tick, value)
    checks = {int(tick) for _, tick, _ in levels}
    assert len(checks) >= minimum
    need = {int(r[2]) for r in seq if int(r[2]) >= 17}
    assert need.issubset(checks), (need, checks)
    return last, len(checks)


def exercise(root, n):
    objects = root / "obj"
    objects.mkdir()
    base = objects / "obj"
    paused = objects / "paused"
    with base.open("xb") as f:
        f.truncate(SIZE)
    init = TEMP / "ramfs.cpio"
    init.unlink(missing_ok=True)
    init.symlink_to(TEMP / f"ramfs-{n}.cpio")
    with runner(f"boot-{n}", boot=True) as (proc, log):
        token = wait_guest(proc, 9, 60)[0][0]
        snapshot(root / "initial", base, "full")
        base_tick = check_serial(records(), token, 0, True)
        assert base_tick < 17 and "PAYLOAD " not in SERIAL.read_text(errors="replace")
    base_hash = image_digest(base)
    digest = expected(token, n)
    clone(base, paused)
    with runner(f"write-{n}") as (proc, log):
        result = restore(proc, root / "initial", base, 11)
        wait_guest(proc, 20 - base_tick, 60)
        snapshot(root / "saved", paused, "incremental")
        seed_tick, checks = witness(token, n, digest, base_tick, 3)
        assert seed_tick >= 20
        result.update(branch(log, "template"))
        assert "PagemapAnon snapshot:" in log.read_text(errors="replace")
        emit(
            "CAPTURE",
            token=token,
            payload_mib=n,
            template_tick=base_tick,
            prior=seed_tick,
            guest_hash=digest,
            checks=checks,
            **result,
        )
    first_hash = None
    for mode in ("immediate", "evicted"):
        with runner(f"{mode}-{n}") as (proc, log):
            with paused.open("r+b") as f:
                if mode == "evicted":
                    release(f)
                cached = resident(f)
            result = restore(proc, root / "saved", paused, 3)
            api("vm.pause")
            assert api("vm.info")["state"].lower() == "paused"
            last, count = witness(token, n, digest, seed_tick, 3)
            mode_expected = (
                "overlay" if n == 448 else "resident" if mode == "immediate" else "private"
            )
            result.update(branch(log, mode_expected))
            assert (cached > QUARTER) == (mode_expected == "resident")
            if mode_expected == "overlay":
                assert result["dirty_bytes"] >= n * MIB
            api("vm.resume")
            wait_guest(proc, result["samples"] + 2, 30)
            api("vm.pause")
            final, count = witness(token, n, digest, seed_tick, 5)
            assert final >= last + 1
            api("vm.resume")
            api("vm.delete")
        image = image_digest(paused)
        if first_hash is None:
            first_hash = image
        assert first_hash == image and image != base_hash
        emit(
            "WORKLOAD",
            token=token,
            payload_mib=n,
            guest_hash=digest,
            image=image,
            phase=mode,
            prior=seed_tick,
            tick_last=last,
            tick_after_resume=final,
            checks=count,
            cached=cached,
            **result,
        )
    assert image_digest(base) == base_hash and not SOCKET.exists()
    emit("TEMPLATE_OK", bytes=SIZE, sha256=base_hash, payload_mib=n)


if __name__ == "__main__":
    for size in [448, 576]:
        with tempfile.TemporaryDirectory(prefix="vmm-", dir=os.environ["REFLINK_TEST_DIR"]) as root:
            exercise(Path(root), size)
        assert not Path(root).exists()
    print("GUEST_CLEANUP OK")
