"""Use the original working-set VMM to pause and the overlay VMM to restore."""

import hashlib
import os
import re
import struct
import tempfile
import time
from pathlib import Path

import guest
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
from pressure import expected, witness

PRODUCER = Path(os.environ["GITHUB_WORKSPACE"]) / "producer/hypervisor/target/debug/cube-hypervisor"
CONSUMER = guest.VMM
MODE = Path("/etc/cube/snapshot-resident-pages")


def check_resume(token, n, digest, prior, tail):
    # A pause can split READS, PAYLOAD and WITNESS for a tick across two VMM serial files.
    current = SERIAL.read_text(errors="replace")
    joined = tail + current
    seq = guest.RECORD.findall(joined)
    last = check_serial(seq, token, prior, False)
    assert len(seq) >= 4 and int(seq[0][2]) == prior + 1
    complete = {int(r[2]) for r in seq}
    h = hashlib.sha256()
    for i in range(240):
        h.update(struct.pack("<QQ", int(token, 16), 5000 + i) * (MIB // 16))
    clean = h.hexdigest()
    for pattern, expected in [
        (r"READS (\d+) ([0-9a-f]{64}) END", clean),
        (rf"PAYLOAD {n} (\d+) ([0-9a-f]{{64}}) END", digest),
    ]:
        full = re.findall(pattern, joined)
        resumed = re.findall(pattern, current)
        assert all(value == expected for _, value in full)
        assert complete.issubset({int(i) for i, _ in full})
        assert len(complete.intersection(int(i) for i, _ in resumed)) >= 3
    return last, clean, len(complete)


def read_path(log):
    text = log.read_text(errors="replace")
    if "clone is resident" in text:
        return branch(log, "resident")
    if "covers more than 1/4" in text:
        return branch(log, "private")
    return branch(log, "overlay")


def check_pause(log, enabled):
    text = log.read_text(errors="replace")
    data = re.search(
        r"PagemapAnon snapshot: total=(\d+) bytes .*?anon=(\d+) bytes .*?reused_frozen_scan=(true|false)",
        text,
    )
    assert data and int(data[1]) == SIZE
    assert (data[3] == "true") == enabled
    hints = re.findall(
        r"Working-set read ahead phase=pause advised=(\d+) ranges=(\d+) us=(\d+)", text
    )
    assert len(hints) == int(enabled), hints
    return dict(
        anon=int(data[2]),
        advice=int(hints[0][0]) if enabled else 0,
        requests=int(hints[0][1]) if enabled else 0,
    )


def exercise(parent, n):
    obj = parent / "obj"
    obj.mkdir()
    template = obj / "obj"
    ramfs = TEMP / "ramfs.cpio"
    ramfs.unlink(missing_ok=True)
    ramfs.symlink_to(TEMP / f"ramfs-{n}.cpio")
    with template.open("xb") as f:
        f.truncate(SIZE)
    guest.VMM = PRODUCER
    with runner(f"boot-{n}", boot=True) as (proc, log):
        token = wait_guest(proc, 9, 60)[0][0]
        snapshot(parent / "initial", template, "full")
        template_tick = check_serial(records(), token, 0, True)
        assert template_tick < 17
    base_hash = image_digest(template)
    digest = expected(token, n)
    for trial, enabled in enumerate((False, True, True, False), 1):
        tag = f"{n}-{trial}"
        source = parent / tag
        paused = obj / tag
        clone(template, paused)
        assert not MODE.exists()
        guest.VMM = PRODUCER
        if enabled:
            MODE.write_text("read\n")
        try:
            with runner("capture-" + tag) as (proc, log):
                restore(proc, parent / "initial", template, 11)
                wait_guest(proc, 20 - template_tick, 60)
                before = time.monotonic()
                snapshot(source, paused, "incremental")
                pause_ms = round((time.monotonic() - before) * 1000, 2)
                with paused.open("rb") as f:
                    initial = resident(f)
                meta = check_pause(log, enabled)
                prev, count = witness(token, n, digest, template_tick, 3)
                before_pause = SERIAL.read_text(errors="replace")
                last_record = list(guest.RECORD.finditer(before_pause))[-1]
                tail = before_pause[last_record.end() :]
                assert ("memory-prefault-section" in (source / "state.json").read_text()) == enabled
            emit(
                "WRITER",
                tag=tag,
                enabled=enabled,
                token=token,
                prior=prev,
                dirty_hash=digest,
                checks=count,
                pause_ms=pause_ms,
                at_pause=initial,
                **meta,
            )
        finally:
            if enabled:
                MODE.unlink(missing_ok=True)
        guest.VMM = CONSUMER
        for phase in ["warm", "released"]:
            # Only the first observation uses the file's post-pause residency.
            if phase == "released":
                with paused.open("r+b") as f:
                    release(f)
            with runner("read-" + tag + "-" + phase) as (proc, log):
                with paused.open("rb") as f:
                    cached = resident(f)
                result = restore(proc, source, paused, 4)
                api("vm.pause")
                last, clean, checked = check_resume(token, n, digest, prev, tail)
                result["validated_ticks"] = checked
                result["serial_tail_bytes"] = len(tail.strip())
                result.update(read_path(log))
                assert not cached if phase == "released" else cached > 0
                if cached > QUARTER:
                    assert "clone is resident" in result.get("reason", "")
                api("vm.resume")
                api("vm.delete")
            image = image_digest(paused)
            if phase == "warm":
                first = image
            assert image == first
            emit(
                "HANDOFF",
                tag=tag,
                enabled=enabled,
                phase=phase,
                prior=prev,
                tick_last=last,
                cached=cached,
                token=token,
                template_data=clean,
                updated_data=digest,
                pause_image=image,
                **result,
            )
        paused.unlink()
        assert image_digest(template) == base_hash
    emit("HANDOFF_BASE", size_mib=n, template=base_hash, token=token)


if __name__ == "__main__":
    for size in (448, 480):
        with tempfile.TemporaryDirectory(
            prefix="pair-", dir=os.environ["REFLINK_TEST_DIR"]
        ) as root:
            exercise(Path(root), size)
        assert not Path(root).exists() and not MODE.exists() and not SOCKET.exists()
    print("PAIR_CLEANUP OK")
