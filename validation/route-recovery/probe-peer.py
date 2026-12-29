"""Real per-Pod route checks in a disposable single-node Firecracker cluster."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time

from rounds import api, clock, cr, emit, evidence, fc_rss, http, kube, make_sandbox, ms, ns, reachable, remove, sessions, verify
from slots import member

assert os.environ["GITHUB_REPOSITORY"] == "lilong555/fast-sandbox"
assert os.environ["KIND_CLUSTER"] == "native-latency"
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
case = os.environ["VARIANT"]
assert case in ("new", "old")


def pod():
    p, = json.loads(kube("get", "pods", "-l", "app=sandbox-fastlet", "-o", "json"))["items"]
    assert not p["metadata"].get("deletionTimestamp")
    st = {x["name"]: x for x in p["status"]["containerStatuses"]}
    proxy = st["fastlet-proxy"]
    return dict(
        uid=p["metadata"]["uid"], name=p["metadata"]["name"],
        fastlet_restarts=st["fastlet"]["restartCount"],
        proxy_restarts=proxy["restartCount"], proxy=proxy["containerID"].rsplit("/", 1)[-1],
    )


def get(port, path="/readyz", hdr=None):
    try:
        return http(port, "GET", path, headers=hdr, timeout=0.75)[0]
    except Exception:
        return 0


def slots():
    try:
        status, payload = http(15758, "GET", "/metrics", timeout=1.0)
        assert status == 200
        found = re.findall(r'^fast_sandbox_fastlet_admission_slots\{state="([^"]+)"\} ([\d.]+)$', payload.decode(), re.M)
        return {k: int(float(v)) for k, v in found}
    except Exception:
        return {}


@contextmanager
def forward(name, first, second):
    with (evidence / f"port-{first}.txt").open("a") as out:
        proc = sp.Popen(["kubectl", "-n", ns, "port-forward", "pod/" + name, f"{first}:{second}"], stdout=out, stderr=sp.STDOUT)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(7)


def await_ok(port, seconds):
    until = clock() + seconds
    while clock() < until:
        if get(port) == 200:
            return
        time.sleep(0.1)
    raise TimeoutError(f"Service on {port} did not recover")


def guest_check(item):
    sid, old, token, probe, tick = item
    hdr = reachable(sid, timeout=90)
    assert hdr["x-execd-access-token"] == old["x-execd-access-token"]
    return verify(hdr, token, probe, tick) > tick


def delayed_gone(sid, t):
    result, _ = api("DELETE", "/" + sid)
    accepted = ms(t)
    emit("delete-received", code=result, at=accepted, sid=sid)
    if result not in [200, 202, 204, 404]:
        return dict(code=result, accepted=accepted)
    for _ in range(250):
        if api("GET", "/" + sid)[0] == 404 and not cr(sid):
            sessions.discard(sid)
            return dict(code=result, accepted=accepted, gone=ms(t))
        time.sleep(0.25)
    return dict(code=result, accepted=accepted)


def signal_command(p, uid, action):
    return ["sudo", "env", "-i", "PATH=/usr/bin:/bin",
            "GITHUB_REPOSITORY=lilong555/fast-sandbox", "RUNNER_ENVIRONMENT=github-hosted",
            "KIND_CLUSTER=native-latency", "/usr/bin/python3", "-u",
            str(Path("probe-signal.py").resolve()), p["uid"], p["proxy"], uid, action]


def run_one(num, seconds):
    assert not sessions and not fc_rss()
    target = member()
    sibling = member()
    victim, victim_header = make_sandbox()
    uids = {sid: cr(sid)["uid"] for sid in [target[0], sibling[0], victim]}
    assert len(set(uids.values())) == 3 and len(fc_rss()) == 3
    before = pod()
    uid = uids[target[0]]
    assert before["fastlet_restarts"] == 0
    confirmation = sp.check_output(signal_command(before, uid, "check"), text=True).strip()
    assert confirmation.startswith("CONFIRMED ")
    emit("fixture", check=confirmation, trial=num, uids=uids, planned_hold=seconds, variant=case)
    with forward(before["name"], 15758, 5758) as fast, ThreadPoolExecutor(3) as pool:
        await_ok(15758, 15)
        # The exported admission gauge is sampled on manager State() reads.
        # Check actual client traffic and all three runtime identities as well.
        barrier_start = clock()
        initial = slots()
        baseline = initial
        while baseline.get("running") != 3 and ms(barrier_start) < 55000:
            time.sleep(0.5)
            baseline = slots()
        emit("admission-baseline", initial=initial, settled=baseline, waited_ms=ms(barrier_start), trial=num)
        assert baseline["used"] == 3 and baseline["running"] == 3 and baseline["deleting"] == 0, baseline
        for sid in uids:
            active = cr(sid)
            assert active["state"] == "Ready" and active["uid"] == uids[sid]
        assert len(fc_rss()) == 3
        assert all(get(18081, "/ping", x) == 200 for x in (target[1], sibling[1], victim_header))
        mode = "hold" if seconds else "control"
        proc = sp.Popen(signal_command(before, uid, mode), stdin=sp.PIPE, stdout=sp.PIPE, text=True)
        header = proc.stdout.readline().strip()
        start = clock()
        probes, old, deletion, confirmation_ms, command_result = [], None, None, None, None
        duration = seconds or 15
        try:
            assert header.startswith("PROXY_RESTART "), header
            while clock() < start + duration:
                row = dict(t=ms(start), ready=get(15758), vmm=len(fc_rss()))
                row["slots"] = slots()
                ping = pool.submit(get, 18081, "/ping", sibling[1])
                if confirmation_ms is None and row["t"] >= 400:
                    try:
                        check = pod()
                        if check["proxy_restarts"] > before["proxy_restarts"] and check["proxy"] != before["proxy"]:
                            confirmation_ms = ms(start)
                    except (KeyError, ValueError):
                        pass
                if deletion is None and (confirmation_ms is not None or ms(start) > 4500):
                    emit("delete-request", trial=num, at=ms(start), sid=victim)
                    deletion = pool.submit(delayed_gone, victim, start)
                row["peer_ping"] = ping.result()
                row["until"] = ms(start)
                if row["peer_ping"] == 200 and row["t"] > 3500 and command_result is None:
                    command_result = pool.submit(guest_check, sibling)
                probes.append(row)
                if command_result is not None and command_result.done() and command_result.exception() is None and command_result.result():
                    row["command_done"] = True
                signature = row["ready"], row["vmm"], row["peer_ping"], row["slots"]
                if signature != old:
                    emit("peer-sample", trial=num, **row)
                    old = signature
                time.sleep(0.3)
        finally:
            proc.stdin.close()
            released = proc.stdout.read().strip()
            assert proc.wait(7) == 0
            if seconds:
                assert released.startswith("RELEASED "), released
                hold_ms = (int(released.split()[1]) - int(header.split()[1])) / 1e6
            else:
                hold_ms = 0
            cut = ms(start)
            emit("released", trial=num, hold_ms=hold_ms, elapsed=cut, restart_seen=confirmation_ms)
        assert fast.poll() is None and deletion is not None
        result = deletion.result(timeout=85)
        await_ok(15758, 100)
        restored_ms = ms(start)
        if command_result:
            assert command_result.result(timeout=100)
        target_ok = guest_check(target)
        peer_ok = guest_check(sibling)
        final = pod()
        assert uid == cr(target[0])["uid"] and uids[sibling[0]] == cr(sibling[0])["uid"]
        assert final["uid"] == before["uid"] and not final["fastlet_restarts"]
        assert final["proxy_restarts"] == before["proxy_restarts"] + 1, (before["proxy_restarts"], final["proxy_restarts"])
        if victim in sessions:
            remove(victim)
        new_id, hdr = make_sandbox()
        assert get(18081, "/ping", hdr) == 200
        remove(new_id)
        steady = [q for q in probes if 4000 <= q["t"] and q["until"] < 1000 * duration]
        assert len(steady) >= 2
        report = dict(trial=num, variant=case, hold_ms=round(hold_ms), delete=result,
                      markers=target_ok and peer_ok, ready_after_ms=restored_ms, peer_command=bool(command_result),
                      steady=len(steady), ping_ok=sum(q["peer_ping"] == 200 for q in steady),
                      ready_ok=sum(q["ready"] == 200 for q in steady),
                      min_vmm=min(q["vmm"] for q in steady), max_deleting=max(q["slots"].get("deleting", -1) for q in steady),
                      command_seen_ms=next((r["until"] for r in probes if r.get("command_done")), None),
                      new_create=True, fastlet_restarts=final["fastlet_restarts"],
                      proxy_restarts=final["proxy_restarts"] - before["proxy_restarts"])
        assert report["markers"]
        emit("probe-report", **report)
        (evidence / f"probe-{num}.json").write_text(json.dumps(dict(summary=report, samples=probes), indent=2))
    for sid in list(sessions):
        remove(sid)
    assert not fc_rss() and not sessions
    return report


try:
    # A normal restart controls for the proxy outage with every guest responsive.
    seconds = int(os.environ["HOLD_SECONDS"])
    assert seconds in (25, 0)
    run_one(1, seconds)
finally:
    for sid in list(sessions):
        try:
            remove(sid)
        except Exception as error:
            emit("cleanup-exception", kind_name=type(error).__name__, sid=sid)
    assert not sessions and not fc_rss() and not kube("get", "sandboxes.sandbox.fast.io", "-o", "name").strip()
    emit("all-clean", guests=len(fc_rss()), sessions=len(sessions), fastlet_restarts=pod()["fastlet_restarts"])
