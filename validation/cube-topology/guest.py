"""Boot two pinned VMMs with the CPU layout used by CubeShim and check full snapshots."""
import json
import os
import re
import tempfile
from pathlib import Path
from types import ModuleType

root = Path(os.environ["GITHUB_WORKSPACE"])
temp = Path(os.environ["RUNNER_TEMP"])
cycle = ModuleType("cycle")
body = (root / "validation/cube-overlay/guest.py").read_text()
assert body.count('"boot=1",') == 1
body = body.replace('"boot=1",', 'cpu_layout,')
exec(compile(body, "cycle.py", "exec"), cycle.__dict__)
assert not cycle.SOCKET.exists()
layout = json.loads((temp / "shape.json").read_text())
assert layout["kvm"] <= 80 and layout["adjusted"] <= 80, layout
tools = temp / "tools"


def choose(key):
    cycle.VMM = tools / ("vmm-" + key)
    assert cycle.VMM.is_file()


def pins(text):
    counts = [int(v) for v in re.findall(r"GUEST_CPUS (\d+)", text)]
    assert counts
    return set(counts)


def expect_failure(cpus, index):
    choose("stock")
    cycle.cpu_layout = f"boot={cpus},topology=1:{cpus}:1:1"
    tag = f"rejected-{cpus}-{index}"
    proc, log = cycle.start(tag, True)
    try:
        rc = proc.wait(timeout=25)
        detail = log.read_text(errors="replace").lower()
        print("REJECTION_LOG", [s[-320:] for s in detail.splitlines() if "cpuid" in s][-2:])
        assert "failed to create cpuid" in detail and not cycle.records()
        cycle.emit("REJECTION", cpus=cpus, attempt=index, rc=rc, reason="failed to create CpuId")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        cycle.SOCKET.unlink(missing_ok=True)
        cycle.SERIAL.unlink(missing_ok=True)


def run_case(key, cpus, topology, directory, destinations):
    choose(key)
    case = f"{key}-{cpus}-{int(topology)}"
    cycle.cpu_layout = f"boot={cpus}" + (f",topology=1:{cpus}:1:1" if topology else "")
    memory = directory / case
    folder = directory / ("snap-" + case)
    with memory.open("xb") as f:
        f.truncate(cycle.SIZE)
    with cycle.runner(case, boot=True) as (proc, log):
        seq = cycle.wait_guest(proc, 4, 45)
        token = seq[0][0]
        assert pins(cycle.SERIAL.read_text(errors="replace")) == {cpus}
        assert cycle.api("vm.info")["state"].lower() == "running"
        cycle.snapshot(folder, memory, "full")
        prior = cycle.check_serial(cycle.records(), token, 0, True)
        cycle.emit("BOOT", variant=key, cpus=cpus, topology=topology, ticks=prior)
    fingerprint = cycle.image_digest(memory)
    for variant in destinations:
        choose(variant)
        with cycle.runner(f"load-{case}-{variant}") as (proc, log):
            data = cycle.restore(proc, folder, memory, 5)
            cycle.api("vm.pause")
            assert cycle.api("vm.info")["state"].lower() == "paused"
            seq = cycle.records()
            tick = cycle.check_serial(seq, token, prior, False)
            assert pins(cycle.SERIAL.read_text(errors="replace")) == {cpus}
            cycle.api("vm.resume")
            more = cycle.wait_guest(proc, len(seq) + 3, 20)[len(seq):]
            last = cycle.check_serial(more, token, tick, False)
            cycle.api("vm.delete")
        assert cycle.image_digest(memory) == fingerprint
        cycle.emit("SNAPSHOT", sender=key, receiver=variant, cpus=cpus, topology=topology,
                   original_tick=prior, restored_tick=tick, resumed_tick=last,
                   digest_verified=True, heartbeat_ms=data['first_heartbeat_ms'])
    memory.unlink()


with tempfile.TemporaryDirectory(dir=os.environ["REFLINK_TEST_DIR"]) as name:
    directory = Path(name)
    overflow = layout["configured"] > 80
    if overflow:
        for n in (1, 2):
            for i in (1, 2):
                expect_failure(n, i)
        run_case("stock", 1, False, directory, ("candidate",))
        run_case("candidate", 1, True, directory, ("candidate",))
        run_case("candidate", 2, True, directory, ("candidate",))
    else:
        run_case("stock", 1, True, directory, ("candidate",))
        run_case("candidate", 1, True, directory, ("stock", "candidate"))
        run_case("candidate", 2, True, directory, ("stock", "candidate"))
assert not cycle.SOCKET.exists() and not cycle.SERIAL.exists() and not directory.exists()
print("VMM_CLEAN")
