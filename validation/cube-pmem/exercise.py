"""Count only successful syncs of our disposable virtio-pmem file during guest transitions."""

import contextlib
import hashlib
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cube-overlay"))
import guest

guest.SIZE = 512 << 20
H = guest.TEMP
PAT = re.compile(r"DEVICE ([0-9a-f]{16}) 1 (\d+) (\d+) ([a-f0-9]{64}) END")
MARK = b"cube-pmem-temporary-backing-file"
OFFSET = 16 << 20


def block(token, tick):
    return struct.pack("<QQ", int(token, 16), tick) * 256


def trace_count(path, tag):
    lines = []
    for trace in H.glob(tag + ".sys.*"):
        lines.extend(line for line in trace.read_text().splitlines() if "<" + str(path) + ">" in line)
    assert all(re.search(r"\bfsync\(\d+<.*/persistent.img>\)\s+= 0$", line) for line in lines), lines
    return len(lines)


def wait_device(proc, n):
    end = time.monotonic() + 40
    while time.monotonic() < end:
        guest.check_alive(proc)
        if guest.SERIAL.exists():
            text = guest.SERIAL.read_text(errors="replace")
            assert "panic:" not in text and "Kernel panic" not in text, text[-900:]
            if len(PAT.findall(text)) >= n:
                return
        time.sleep(0.02)
    raise TimeoutError("missing guest writes")


def verify(path, token, cpus, previous, boot):
    text = guest.SERIAL.read_text(errors="replace")
    assert text.count("GUEST_START ") == int(boot)
    rows = PAT.findall(text)
    assert rows and len(rows) >= 3
    token = token or rows[0][0]
    for ident, n, tick, digest in rows:
        assert ident == token and int(n) == cpus and int(tick) == previous + 1
        assert hashlib.sha256(block(token, int(tick))).hexdigest() == digest
        previous = int(tick)
    with path.open("rb") as f:
        assert os.pread(f.fileno(), len(MARK), 2 << 20) == MARK
        assert os.pread(f.fileno(), 4096, OFFSET) == block(token, previous)
    return token, previous


@contextlib.contextmanager
def launch(variant, tag, pmem, boot):
    assert os.geteuid() != 0 and guest.SOCKET.exists() is False
    guest.SERIAL.unlink(missing_ok=True)
    args = [
        "strace",
        "-ff",
        "-qq",
        "-yy",
        "-ttt",
        "-e",
        "trace=fsync,fdatasync",
        "-o",
        str(H / (tag + ".sys")),
        str(H / ("vmm-" + variant)),
        "--log-stderr",
        "--coredump",
        "limit=0",
        "-v",
        "--api-socket",
        "path=" + str(guest.SOCKET),
        "--seccomp",
        "process",
    ]
    if boot:
        args += [
            "--kernel",
            str(H / "vmlinux"),
            "--initramfs",
            str(H / "ramfs.cpio"),
            "--cpus",
            "boot=2,topology=1:2:1:1" if variant == "joint" else "boot=1",
            "--memory",
            "size=512M,shared=off",
            "--pmem",
            f"file={pmem},size=128M,discard_writes=off,id=pmem0",
            "--cmdline",
            "console=ttyS0,115200n8 loglevel=5 earlyprintk=ttyS0 reboot=k panic=-1 rdinit=/init",
            "--serial",
            "file=" + str(guest.SERIAL),
            "--console",
            "off",
        ]
    log = H / (tag + ".log")
    with log.open("wb") as fd:
        proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=fd, stderr=subprocess.STDOUT, start_new_session=True
        )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            guest.check_alive(proc)
            try:
                guest.api("vmm.ping")
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.03)
        else:
            raise TimeoutError("VMM did not start")
        yield proc
        guest.api("vmm.shutdown")
        assert proc.wait(timeout=15) == 0
    except BaseException:
        print("VMM_FAILURE", tag, log.read_text(errors="replace")[-1600:])
        if guest.SERIAL.exists():
            print("CONSOLE", guest.SERIAL.read_text(errors="replace")[-1250:])
        raise
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        guest.SERIAL.unlink(missing_ok=True)
        guest.SOCKET.unlink(missing_ok=True)
    guest.emit("PMEM_REAP", phase=tag, exit=proc.returncode, closed=True)


def test(root, variant):
    path = root / "persistent.img"
    with path.open("xb") as f:
        f.truncate(128 << 20)
        f.seek(2 << 20)
        f.write(MARK)
    cpus = 2 if variant == "joint" else 1
    prev = 0
    token = None
    for index in range(3):
        boot = index == 0
        tag = f"{variant}-{index}"
        with launch(variant, tag, path, boot) as proc:
            if not boot:
                source = root / f"state-{index - 1}"
                backing = root / f"memory-{index - 1}"
                guest.api(
                    "vm.resume-from-snapshot",
                    dict(
                        source_url=source.as_uri(),
                        memory_vol_url=str(backing),
                        prefault=False,
                        dirty_log=False,
                    ),
                )
            wait_device(proc, 4)
            before = trace_count(path, tag)
            state = guest.api("vm.info")
            assert state["state"].lower() == "running" and state["memory_actual_size"] == guest.SIZE
            guest.api("vm.pause")
            paused = trace_count(path, tag)
            token, first = verify(path, token, cpus, prev, boot)
            guest.api("vm.pause")
            repeated = trace_count(path, tag)
            assert guest.api("vm.info")["state"].lower() == "paused"
            guest.api("vm.resume")
            wait_device(proc, first - prev + 3)
            if index < 2:
                output = root / f"memory-{index}"
                if boot:
                    with output.open("xb") as mem:
                        mem.truncate(guest.SIZE)
                else:
                    guest.clone(backing, output)
                guest.snapshot(root / f"state-{index}", output, "full" if boot else "incremental")
            else:
                guest.api("vm.pause")
            end = trace_count(path, tag)
            token, last = verify(path, token, cpus, prev, boot)
            assert last >= first + 3
            guest.emit(
                "PMEM",
                build=variant,
                from_state=["boot", "full", "incremental"][index],
                cpus=cpus,
                before=before,
                at_pause=paused,
                at_repeat=repeated,
                after_second_pause=end,
                preceding=prev,
                first=first,
                last=last,
                marker=hashlib.sha256(block(token, last)).hexdigest(),
            )
            assert paused == before + 1 and repeated == paused and end == paused + 1
            if not boot:
                assert before == int(variant == "stock"), (variant, before)
            if index == 2:
                guest.api("vm.resume")
                guest.api("vm.delete")
            prev = last
    assert not guest.SOCKET.exists() and not guest.SERIAL.exists()


if __name__ == "__main__":
    assert os.stat("/dev/kvm").st_gid == os.getegid()
    for name in ("stock", "pmem", "joint"):
        with tempfile.TemporaryDirectory(dir=os.environ["REFLINK_TEST_DIR"], prefix="cycle-") as folder:
            test(Path(folder), name)
        assert not Path(folder).exists()
    print("PMEM_CLEAN")
