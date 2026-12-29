"""A bounded fixture for a single guest and proxy on a disposable hosted runner."""
import os
import re
import signal
import sys
import time
from pathlib import Path

assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
assert os.environ["GITHUB_REPOSITORY"] == "lilong555/fast-sandbox"
assert os.environ["KIND_CLUSTER"] == "native-latency"
pod, proxy_container, target, how = sys.argv[1:]
assert re.fullmatch(r"[0-9a-f-]{36}", pod)
assert re.fullmatch(r"[0-9a-f]{64}", proxy_container)
assert re.fullmatch(r"[0-9a-f-]{36}", target)
assert how in ["check", "hold", "control"]
matches = {"firecracker": [], "fastlet-proxy": []}
for p in Path("/proc").glob("[0-9]*/comm"):
    try:
        name = p.read_text().strip()
        if name not in matches:
            continue
        folder = p.parent
        args = (folder / "cmdline").read_bytes().decode().split("\0")
        cgroup = (folder / "cgroup").read_text().replace("_", "-")
        if name == "fastlet-proxy":
            if proxy_container not in cgroup:
                continue
            assert pod in cgroup
        else:
            if "--id" not in args or args[args.index("--id") + 1] != target[:32]:
                continue
            assert "--api-sock" in args
        matches[name].append(int(folder.name))
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        continue
assert all(len(v) == 1 for v in matches.values()), {k: len(v) for k, v in matches.items()}
guest = matches["firecracker"][0]
proxy = matches["fastlet-proxy"][0]
assert min(guest, proxy) > 1
if how == "check":
    print("CONFIRMED", guest, proxy, flush=True)
    sys.exit(0)

def notify(fd, sig):
    signal.pidfd_send_signal(fd, sig)

def resumed(*_):
    raise SystemExit(1)

for signo in [signal.SIGTERM, signal.SIGINT, signal.SIGALRM]:
    signal.signal(signo, resumed)
signal.alarm(37)
with_fd = os.pidfd_open(guest)
with_proxy = os.pidfd_open(proxy)
try:
    if how == "hold":
        notify(with_fd, signal.SIGSTOP)
        for _ in range(80):
            if Path(f"/proc/{guest}/stat").read_text().split()[2] == "T":
                break
            time.sleep(0.01)
        else:
            raise RuntimeError("guest did not stop")
    print("PROXY_RESTART", time.time_ns(), flush=True)
    notify(with_proxy, signal.SIGTERM)
    if how == "hold":
        # The test ends the hold by closing stdin. A separate watchdog bounds it.
        sys.stdin.readline()
finally:
    if how == "hold":
        notify(with_fd, signal.SIGCONT)
        print("RELEASED", time.time_ns(), flush=True)
    os.close(with_proxy)
    os.close(with_fd)
    signal.alarm(0)
