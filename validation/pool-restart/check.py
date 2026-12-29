"""Pool edits, controller restarts, and same-name task reuse on real Kind workloads."""

import json
import os
import subprocess as sp
import time
from concurrent.futures import ThreadPoolExecutor

BUILD = os.environ["VARIANT"]
B = "batchsandboxes.sandbox.opensandbox.io"
P = "pools.sandbox.opensandbox.io"
EDITED = ["edit-a", "edit-b", "edit-c"]
SOURCES = EDITED + ["stable", "different"]
TARGET = "target"
POOLS = SOURCES + [TARGET]
clock = time.monotonic
begin = clock()


def k(*args, body=None):
    proc = sp.run(
        ["kubectl", "-n", "default", "--request-timeout=20s", *args],
        input=json.dumps(body) if body else None,
        capture_output=True,
        text=True,
        timeout=50,
    )
    if proc.returncode:
        raise RuntimeError((args, proc.returncode, proc.stderr[:260]))
    return proc.stdout


def log(label, **obj):
    print(
        "POOL",
        json.dumps(dict(t=round(clock() - begin, 3), stage=label, version=BUILD, **obj), sort_keys=True),
        flush=True,
    )


def calls(items, func):
    with ThreadPoolExecutor(max_workers=6) as workers:
        return dict(zip(items, workers.map(func, items)))


def observe():
    state = {"batch": {}, "pods": {}, "pools": {}}
    for item in json.loads(k("get", B + "," + P + ",pods", "-o", "json"))["items"]:
        meta = item["metadata"]
        name = meta["name"]
        status = item.get("status", {})
        a = meta.get("annotations", {})
        if item["kind"] == "Pool":
            state["pools"][name] = [status.get("available", 0), status.get("allocated", 0)]
        elif item["kind"] == "BatchSandbox":
            bound = json.loads(a.get("sandbox.opensandbox.io/alloc-status", "{}"))
            done = json.loads(a.get("sandbox.opensandbox.io/alloc-released", "{}"))
            state["batch"][name] = dict(
                uid=meta["uid"],
                ref=item["spec"].get("poolRef"),
                source=bound.get("poolRef"),
                pods=bound.get("pods") or [],
                released=done.get("pods") or [],
                terminal=[status.get("taskSucceed", 0), status.get("taskFailed", 0)],
                ready=status.get("ready", 0),
                finalizers=meta.get("finalizers", []),
            )
        elif item["kind"] == "Pod" and "series" in meta.get("labels", {}):
            data = (status.get("containerStatuses") or [{}])[0]
            rec = json.loads(a.get("sandbox.opensandbox.io/restart-record", "{}"))
            state["pods"][name] = dict(
                pool=meta["labels"]["series"],
                uid=meta["uid"],
                container=data.get("containerID"),
                ready=bool(data.get("ready")) and not meta.get("deletionTimestamp"),
                record=rec.get("id"),
                restarts=data.get("restartCount", 0),
            )
    return state


def wait(label, predicate, timeout=150):
    start = clock()
    while True:
        state = observe()
        if predicate(state):
            log(label, **state)
            return state
        if clock() - start > timeout:
            log("timeout-" + label, **state)
            raise TimeoutError(label)
        time.sleep(0.45)


def inspect(stage, state):
    def read(pod):
        lines = k(
            "exec",
            pod,
            "--",
            "sh",
            "-c",
            "test ! -d /tmp/job-output || echo output; if test -f /trial/calls; then cat /trial/calls; fi",
        ).splitlines()
        return lines

    events = calls(sorted(state["pods"]), read)
    log(stage, events=events)
    return events


def create(kind, name, spec):
    k(
        "create",
        "-f",
        "-",
        body=dict(
            apiVersion="sandbox.opensandbox.io/v1alpha1", kind=kind, metadata=dict(name=name), spec=spec
        ),
    )


def pool(name):
    app = dict(
        name="main",
        image="local/executor:probe",
        imagePullPolicy="IfNotPresent",
        command=["/usr/local/bin/task-executor"],
        readinessProbe=dict(tcpSocket=dict(port=5758), periodSeconds=1),
        volumeMounts=[
            dict(name="store", mountPath="/var/lib/sandbox"),
            dict(name="trial", mountPath="/trial"),
        ],
    )
    template = dict(
        metadata=dict(labels=dict(series=name)),
        spec=dict(
            automountServiceAccountToken=False,
            containers=[app],
            volumes=[dict(name="store", emptyDir={}), dict(name="trial", emptyDir={})],
            terminationGracePeriodSeconds=5,
        ),
    )
    create(
        "Pool",
        name,
        dict(
            template=template,
            capacitySpec=dict(poolMin=1, poolMax=1, bufferMin=1, bufferMax=1),
            recycleStrategy=dict(type="Restart"),
        ),
    )


def submit(names, index):
    def one(pool):
        task = f"if mkdir /tmp/job-output; then echo created-{index} >>/trial/calls; sleep 1; else echo exists-{index} >>/trial/calls; exit 9; fi"
        create(
            "BatchSandbox",
            names[pool],
            dict(
                poolRef=pool,
                replicas=1,
                taskResourcePolicyWhenCompleted="Retain",
                taskTemplate=dict(spec=dict(process=dict(command=["sh", "-c", task], execMode="Local"))),
            ),
        )

    calls(SOURCES, one)


def idle(s):
    return (
        not s["batch"]
        and all(s["pools"].get(n) == [1, 0] for n in POOLS)
        and len(s["pods"]) == len(POOLS)
        and all(x["ready"] for x in s["pods"].values())
    )


def finished(s, names, clean=True):
    return s["pools"].get(TARGET) == [1, 0] and all(
        s["pools"].get(p) == [0, 1]
        and (b := s["batch"].get(name))
        and b["source"] == p
        and len(b["pods"]) == 1
        and not b["released"]
        and (b["terminal"] == [1, 0] if clean else sum(b["terminal"]) == 1)
        for p, name in names.items()
    )


def recovery():
    k("delete", "pod", "pool-manager", "--wait=true", "--timeout=35s")
    k(
        "run",
        "pool-manager",
        "--image=local/executor:probe",
        "--restart=Never",
        "--image-pull-policy=Never",
        "--env=POD_NAMESPACE=default",
        '--overrides={"spec":{"serviceAccountName":"pool-controller"}}',
        "--command",
        "--",
        "/usr/local/bin/manager",
        "--health-probe-bind-address=:18333",
    )
    k("wait", "pod/pool-manager", "--for=condition=Ready", "--timeout=80s")
    time.sleep(8)


def main():
    assert (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and k("config", "current-context").strip() == "kind-kind"
    )
    calls(POOLS, pool)
    first = wait("warm", idle)
    original = {p: next(n for n, v in first["pods"].items() if v["pool"] == p) for p in POOLS}
    names = {p: "work-" + p for p in SOURCES}
    submit(names, 1)
    a = wait("first", lambda s: finished(s, names))
    k("delete", B, "--all", "--wait=false")
    clear = wait("returned", idle)
    inspect("clean-first", clear)
    assert all(clear["pods"][original[p]]["restarts"] == 1 for p in SOURCES)
    names2 = dict(names, different="new-name")
    submit(names2, 2)
    b = wait("second", lambda s: finished(s, names2))
    for p in SOURCES:
        assert b["batch"][names2[p]]["uid"] != a["batch"][names[p]]["uid"]
        assert b["batch"][names2[p]]["pods"] == [original[p]]
    calls(
        EDITED,
        lambda p: k(
            "patch", B, names2[p], "--type=merge", "-p", json.dumps({"spec": {"poolRef": TARGET}})
        ),
    )

    def edited(s):
        return finished(s, names2) and all(s["batch"][names2[p]]["ref"] == TARGET for p in EDITED)

    b2 = wait("edited", edited)
    left = inspect("edited-output", b2)
    recovery()
    restored = wait("restored", edited)
    assert restored["pods"] == b2["pods"]
    assert inspect("restored-output", restored) == left
    following = {p: "next-" + p for p in SOURCES}
    submit(following, 3)
    time.sleep(8)
    held = observe()
    log("queued", **held)
    assert edited(held) and held["pods"] == b2["pods"]
    assert len(held["batch"]) == 2 * len(SOURCES)
    assert all(
        not held["batch"][n]["pods"] and held["batch"][n]["terminal"] == [0, 0]
        for n in following.values()
    )
    assert inspect("waiting-output", held) == left
    sent = clock()
    k("delete", B, *names2.values(), "--wait=false")
    later = wait(
        "follow", lambda s: len(s["batch"]) == len(SOURCES) and finished(s, following, False), 210
    )
    log("handoff", elapsed_s=round(clock() - sent, 3))
    inspect("next-output", later)
    for name, ref in original.items():
        assert later["pods"][ref]["uid"] == first["pods"][ref]["uid"]
        if name == TARGET:
            assert first["pods"][ref] == later["pods"][ref]
        else:
            assert later["batch"][following[name]]["pods"] == [ref]
    k("delete", B, "--all", "--wait=false")
    final = wait("final", idle, 215)
    inspect("after-last", final)
    k("delete", P, "--all", "--wait=false")
    wait("empty", lambda s: not any(s.values()))
    k("delete", "pod", "pool-manager", "--wait=true", "--timeout=35s")


if __name__ == "__main__":
    main()
