"""End-to-end memory and process witness for Cube Hypervisor snapshots on XFS."""

import contextlib
import ctypes
import fcntl
import hashlib
import http.client
import json
import mmap
import os
import re
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path

MIB = 1 << 20
SIZE = 2 << 30
QUARTER = SIZE // 4
FICLONE = 0x40049409
TEMP = Path(os.environ["RUNNER_TEMP"])
VMM = Path(os.environ["GITHUB_WORKSPACE"]) / "source/hypervisor/target/debug/cube-hypervisor"
SOCKET = Path("/tmp") / ("cube-vmm-" + str(os.getpid()) + ".sock")
SERIAL = TEMP / "console.log"
LIB = ctypes.CDLL(None, use_errno=True)
RECORD = re.compile(r"WITNESS ([0-9a-f]{16}) (\d+) (\d+) ([0-9a-f]{64}) END")


def emit(name, **fields):
    print(name, json.dumps(fields, sort_keys=True), flush=True)


def digest(token, tick):
    h = hashlib.sha256()
    for epoch in [0] * 8 + [max(0, tick - (tick - i - 1) % 8) for i in range(8)]:
        h.update(struct.pack("<QQ", int(token, 16), epoch) * (MIB // 16))
    return h.hexdigest()


def records():
    return RECORD.findall(SERIAL.read_text(errors="replace")) if SERIAL.exists() else []


def check_serial(seq, token, prior, boot):
    text = SERIAL.read_text(errors="replace")
    assert seq and text.count("WITNESS_BOOT") == int(boot), (boot, text[-200:])
    assert "panic:" not in text and "Kernel panic" not in text
    if boot:
        assert f"WITNESS_BOOT {token} 1" in text
    for i, (ident, pid, counter, actual) in enumerate(seq):
        t = int(counter)
        assert (
            ident == token
            and pid == "1"
            and t > 0
            and (t - prior == 1 or (not boot and not i and t - prior == 2))
        ), (ident, token, t, prior)
        expected = digest(ident, t)
        assert actual == expected, (t, expected, actual)
        prior = t
    return prior


def resident(f):
    with mmap.mmap(
        f.fileno(), 0, flags=mmap.MAP_PRIVATE, prot=mmap.PROT_READ | mmap.PROT_WRITE
    ) as mapping:
        ptr = ctypes.addressof(ctypes.c_char.from_buffer(mapping))
        bits = (ctypes.c_ubyte * (len(mapping) // mmap.PAGESIZE))()
        rc = LIB.mincore(ctypes.c_void_p(ptr), ctypes.c_size_t(len(mapping)), bits)
        if rc:
            raise OSError(ctypes.get_errno(), "mincore")
        return sum(x & 1 for x in bits) * mmap.PAGESIZE


def release(f):
    os.fsync(f.fileno())
    for _ in range(30):
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        if resident(f) == 0:
            return
        time.sleep(0.03)
    raise RuntimeError("file still cached after fsync and per-file release")


def clone(src, dst):
    with src.open("rb") as a, dst.open("xb", buffering=0) as b:
        fcntl.ioctl(b.fileno(), FICLONE, a.fileno())
    assert src.stat().st_size == dst.stat().st_size == SIZE
    assert not os.path.samefile(src, dst)


def image_digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def prepare(path, mode):
    # Change the physical layout or page residency only. Keep all guest bytes.
    with path.open("r+b", buffering=0) as f:
        release(f)
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_RANDOM)
        if mode in ("resident", "private"):
            for off in range(0, QUARTER + 16 * MIB, MIB):
                buf = os.pread(f.fileno(), MIB, off)
                assert len(buf) == MIB
                if mode == "private":
                    assert os.pwrite(f.fileno(), buf, off) == MIB
            if mode == "private":
                release(f)
        cached = resident(f)
        assert cached > QUARTER if mode == "resident" else cached == 0, (mode, cached)
    return cached


class API(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(SOCKET))


def api(action, data=None):
    with contextlib.closing(API("localhost", timeout=90)) as client:
        body = json.dumps(data) if data is not None else None
        client.request(
            "GET" if action in ["vm.info", "vmm.ping"] else "PUT",
            "/api/v1/" + action,
            body=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        response = client.getresponse()
        value = response.read()
        assert 200 <= response.status < 300, (action, response.status, value[:700])
        return json.loads(value) if value else {}


def check_alive(proc):
    if proc.poll() is not None:
        raise RuntimeError(f"VMM exited {proc.returncode}")


def wait_guest(proc, need, limit):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        check_alive(proc)
        seq = records()
        if len(seq) >= need:
            return seq
        time.sleep(0.02)
    raise TimeoutError("guest heartbeat")


def start(tag, boot):
    assert os.geteuid() != 0
    assert os.stat("/dev/kvm").st_gid == os.getegid()
    os.close(os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC))
    cmd = [
        str(VMM),
        "--log-stderr",
        "--coredump",
        "limit=0",
        "-v",
        "--api-socket",
        "path=" + str(SOCKET),
        "--seccomp",
        "process",
    ]
    if boot:
        cmd += [
            "--kernel",
            str(TEMP / "vmlinux"),
            "--initramfs",
            str(TEMP / "ramfs.cpio"),
            "--cpus",
            "boot=1",
            "--memory",
            "size=2G,shared=off",
            "--cmdline",
            "console=ttyS0,115200n8 loglevel=5 earlyprintk=ttyS0 reboot=k panic=-1 rdinit=/init",
            "--serial",
            "file=" + str(SERIAL),
            "--console",
            "off",
        ]
    env = dict(os.environ)
    if tag == "disabled":
        env["CUBE_VMM_REFLINK_OVERLAY_RESTORE"] = "0"
    else:
        env.pop("CUBE_VMM_REFLINK_OVERLAY_RESTORE", None)
    assert not SOCKET.exists()
    SERIAL.unlink(missing_ok=True)
    log = TEMP / (tag + ".log")
    with log.open("wb") as fd:
        proc = subprocess.Popen(
            cmd, env=env, stdin=subprocess.DEVNULL, stdout=fd, stderr=subprocess.STDOUT
        )
    return proc, log


@contextlib.contextmanager
def runner(tag, boot=False):
    proc, log = start(tag, boot)
    try:
        end = time.monotonic() + 20
        while time.monotonic() < end:
            check_alive(proc)
            try:
                api("vmm.ping")
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.025)
        else:
            raise TimeoutError("VMM socket")
        yield proc, log
        api("vmm.shutdown")
        assert proc.wait(timeout=15) == 0
    except BaseException:
        print("VMM_FAILURE", tag, "return", proc.poll())
        print(log.read_text(errors="replace")[-4800:])
        if SERIAL.exists():
            print("SERIAL_TAIL", SERIAL.read_text(errors="replace")[-1800:])
        raise
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=4)
        SOCKET.unlink(missing_ok=True)
        SERIAL.unlink(missing_ok=True)
    emit(
        "REAP",
        case=tag,
        exit=proc.returncode,
        socket_absent=not SOCKET.exists(),
        serial_absent=not SERIAL.exists(),
    )


def branch(log, expected):
    text = log.read_text(errors="replace")
    pattern = r"reflink-overlay restore from shared base, (\d+) dirty bytes in (\d+) ranges"
    result = re.findall(pattern, text)
    replay = re.findall(r"reflink-overlay restore replayed (\d+) dirty bytes", text)
    rejected = re.findall(
        r"reflink-overlay restore not applicable \((.*?)\), falling back to share map", text
    )
    legacy = text.count("restore non-shared map, speed up restore by share map memory file")
    if expected in ("resident", "private"):
        assert len(rejected) == 1 and not result and not replay and not legacy
        match = re.search(
            r"^(\d+) of the (\d+) clone is resident"
            if expected == "resident"
            else r"^dirty set (\d+) bytes covers more than 1/4 of the (\d+) clone",
            rejected[0],
        )
        assert match and int(match[1]) > QUARTER and int(match[2]) == SIZE, rejected
        return dict(path="fallback", reason=rejected[0])
    if expected in ("disabled", "unrelated", "template"):
        assert legacy == 1 and not result and not replay and not rejected, (
            result,
            replay,
            rejected,
            legacy,
        )
        return dict(path="legacy")
    assert (
        not legacy
        and not rejected
        and len(result) == len(replay) == 1
        and replay[0] == result[0][0]
    ), (result, replay, rejected)
    copied = int(replay[0])
    assert 0 < copied <= QUARTER
    return dict(path="overlay", dirty_bytes=copied, ranges=int(result[0][1]))


def snapshot(where, memory, kind):
    where.mkdir()
    api(
        "vm.pause2snapshot",
        dict(
            destination_url=where.as_uri(),
            memory_vol_url=str(memory),
            snapshot_type=kind,
            include_memory=True,
            fork=False,
        ),
    )
    assert (where / "config.json").stat().st_size and (where / "state.json").stat().st_size
    assert memory.stat().st_size == SIZE
    api("vmm.ping")


def restore(proc, source, path, n):
    begin = time.monotonic()
    api(
        "vm.resume-from-snapshot",
        dict(source_url=source.as_uri(), memory_vol_url=str(path), prefault=False, dirty_log=False),
    )
    resume = time.monotonic() - begin
    state = api("vm.info")
    assert state["memory_actual_size"] == SIZE
    assert state["state"].lower() == "running", state["state"]
    first = wait_guest(proc, 1, 25)
    first_ms = round((time.monotonic() - begin) * 1000, 2)
    seq = wait_guest(proc, n, 25)
    return dict(
        state=state["state"],
        first_heartbeat_ms=first_ms,
        api_ms=round(resume * 1000, 2),
        tick_first=int(first[0][2]),
        samples=len(seq),
    )


def main(root):
    objects = root / "obj"
    objects.mkdir()
    base = objects / "obj"
    seed = objects / "sample"
    with base.open("xb") as f:
        f.truncate(SIZE)
    with runner("boot", boot=True) as (proc, log):
        seq = wait_guest(proc, 10, 60)
        token = seq[0][0]
        snapshot(root / "initial", base, "full")
        base_tick = check_serial(records(), token, 0, True)
        emit("BASE", token=token, tick=base_tick, bytes=base.stat().st_size)
    base_hash = image_digest(base)
    with runner("template") as (proc, log):
        meta = restore(proc, root / "initial", base, 11)
        clone(base, seed)
        snapshot(root / "saved", seed, "incremental")
        seed_tick = check_serial(records(), token, base_tick, False)
        meta.update(branch(log, "template"))
        assert seed_tick >= base_tick + 10
        assert "PagemapAnon snapshot:" in log.read_text(errors="replace")
        emit("SEED", token=token, tick=seed_tick, **meta)
    # First restore uses the exact inode written by the VMM, without any flush.
    with runner("writeback") as (proc, log):
        with seed.open("rb") as f:
            cached = resident(f)
        meta = restore(proc, root / "saved", seed, 10)
        next_seed = objects / "successor"
        clone(seed, next_seed)
        snapshot(root / "second", next_seed, "incremental")
        next_tick = check_serial(records(), token, seed_tick, False)
        meta.update(branch(log, "writeback"))
        emit(
            "RESTORE",
            case="writeback",
            tick_last=next_tick,
            prior=seed_tick,
            token=token,
            cached=cached,
            **meta,
        )
    seed_hash = image_digest(seed)
    next_hash = image_digest(next_seed)
    assert len({seed_hash, next_hash, base_hash}) == 3
    modes = ["cold", "resident", "private", "unrelated", "disabled"]
    for idx, (src, manifest, prior, checksum) in enumerate(
        [
            (seed, root / "saved", seed_tick, seed_hash),
            (next_seed, root / "second", next_tick, next_hash),
        ]
    ):
        for mode in modes:
            case = f"{idx + 1}-{mode}"
            path = (root if mode == "unrelated" else objects) / case
            clone(src, path)
            cached = prepare(path, mode)
            with runner("disabled" if mode == "disabled" else case) as (proc, log):
                meta = restore(proc, manifest, path, 10)
                api("vm.pause")
                assert api("vm.info")["state"].lower() == "paused"
                seq = records()
                last = check_serial(seq, token, prior, False)
                meta.update(branch(log, mode))
                if meta["path"] == "overlay":
                    assert meta["dirty_bytes"] >= 8 * MIB
                assert last >= prior + 10
                meta["samples"] = len(seq)
                api("vm.resume")
                extra = wait_guest(proc, len(seq) + 3, 10)[len(seq) :]
                final = check_serial(extra, token, last, False)
                api("vm.delete")
            assert image_digest(path) == checksum
            emit(
                "RESTORE",
                case=case,
                token=token,
                prior=prior,
                tick_last=last,
                tick_after_resume=final,
                cached=cached,
                memory_file_unchanged=True,
                **meta,
            )
            path.unlink()
        assert image_digest(src) == checksum
    assert image_digest(base) == base_hash
    assert not SOCKET.exists()
    emit(
        "IMAGES",
        template=base_hash,
        first=seed_hash,
        second=next_hash,
        unchanged=True,
        bytes_each=SIZE,
        marker_bytes=16 * MIB,
    )


if __name__ == "__main__":
    assert mmap.PAGESIZE == 4096
    with tempfile.TemporaryDirectory(prefix="witness-", dir=os.environ["REFLINK_TEST_DIR"]) as root:
        main(Path(root))
    assert not Path(root).exists() and not SOCKET.exists()
    print("GUEST_CLEANUP OK")
