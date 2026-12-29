"""Observe first use, replacements and clean recovery of the same WarmPool template."""

import concurrent.futures
import datetime as dt
import json
import os
import subprocess as sp
import time

NS = "claim-recovery"
GROUPS = ["ready", "backoff", "recovered", "healthy", "idle", "stable"]
POOLS = {f"{g}-{i}": g for i in range(1, 4) for g in GROUPS}
ARRIVAL = {f"arrival-{i}": delay for i, delay in enumerate([12, 20, 28, 36, 44, 52], 1)}
POOLS.update({k: "arrival" for k in ARRIVAL})
START = time.monotonic()
WORK = """
set -e
while [ ! -s /state/fault ]; do sleep 0.25; done
mode="$(cat /state/fault)"
if [ "$mode" = twice ] && [ -f /state/second ]; then exec sleep 1200; fi
if [ -f /state/first ]; then touch /state/second; else touch /state/first; fi
sleep 5
exit 1
"""


def now():
    return round(time.monotonic() - START, 3)


def log(event, **fields):
    print("CLAIM", json.dumps(dict(event=event, t=now(), **fields), sort_keys=True), flush=True)


def k(*args, obj=None, timeout=30):
    return sp.check_output(
        ["kubectl", "-n", NS, *args],
        input=json.dumps(obj) if obj else None,
        timeout=timeout,
        text=True,
    )


def create(kind, name, spec):
    obj = {
        "apiVersion": "extensions.agents.x-k8s.io/v1beta1",
        "kind": kind,
        "metadata": {"name": name},
        "spec": spec,
    }
    return json.loads(k("create", "-f", "-", "-ojson", obj=obj))["metadata"]["uid"]


def uid(obj):
    return obj["metadata"]["uid"]


def owner(obj):
    return next(
        (ref["uid"] for ref in obj["metadata"].get("ownerReferences", []) if ref.get("controller")),
        None,
    )


def cond(obj, which="Ready"):
    return next((r for r in obj.get("status", {}).get("conditions", []) if r["type"] == which), {})


def get():
    items = json.loads(k("get", "pods,sandboxes,sandboxclaims", "-ojson"))["items"]
    active = [o for o in items if not o["metadata"].get("deletionTimestamp")]
    pods = {owner(o): o for o in active if o["kind"] == "Pod"}
    members = {owner(o): o for o in active if o["kind"] == "Sandbox"}
    claims = {uid(o): o for o in active if o["kind"] == "SandboxClaim"}
    return items, pods, members, claims


def status(sb, pod):
    cs = (pod.get("status", {}).get("containerStatuses") or [{}])[0]
    state = cs.get("state", {})
    ready = cond(sb)
    return dict(
        sb=uid(sb),
        pod=uid(pod),
        pod_name=pod["metadata"]["name"],
        restarts=cs.get("restartCount", 0),
        container_ready=cs.get("ready", False),
        state=next(iter(state), None),
        wait=state.get("waiting", {}).get("reason"),
        ready=ready.get("status"),
        reason=ready.get("reason"),
        message=ready.get("message"),
        finished=cond(sb, "Finished").get("status"),
        network=bool(sb.get("status", {}).get("podIPs")),
    )


def member(key, members, pods):
    sb = members.get(key)
    pod = pods.get(uid(sb)) if sb else None
    return status(sb, pod) if pod else None


def usable(v):
    return v and v["ready"] == "True" and v["container_ready"] and v["network"]


def inject(name, pod):
    group = POOLS[name]
    if group != "healthy":
        phase = "twice" if group in ("recovered", "stable") else "persistent"
        k(
            "exec",
            pod,
            "-c",
            "app",
            "--",
            "sh",
            "-ec",
            f"echo {phase} >/state/tmp && mv /state/tmp /state/fault",
        )
    return now()


def probe(pod):
    t = now()
    p = sp.run(
        [
            "kubectl",
            "-n",
            NS,
            "exec",
            pod,
            "-c",
            "app",
            "--",
            "sh",
            "-c",
            "echo started; sleep 8; echo completed",
        ],
        capture_output=True,
        text=True,
        timeout=26,
    )
    lines = p.stdout.strip().splitlines()
    return dict(
        start=t,
        end=now(),
        code=p.returncode,
        started="started" in lines,
        completed=lines == ["started", "completed"],
    )


def should_claim(group, name, rec, age):
    if not rec or not rec["network"]:
        return False
    if group == "arrival":
        return age >= ARRIVAL[name]
    if group == "healthy":
        return usable(rec) and age >= 22
    if group in ("ready", "recovered"):
        return rec["restarts"] == 2 and usable(rec)
    if group == "backoff":
        return rec["restarts"] >= 2 and rec["ready"] == "False" and rec["wait"] == "CrashLoopBackOff"
    return False


def change(rows, t, value):
    if not rows or rows[-1][1] != value:
        rows.append([t, value])


def run(ex, manager):
    sp.run(["kubectl", "create", "namespace", NS], check=True)
    create(
        "SandboxTemplate",
        "shared",
        {
            "podTemplate": {
                "spec": {
                    "terminationGracePeriodSeconds": 2,
                    "volumes": [{"name": "state", "emptyDir": {}}],
                    "containers": [
                        {
                            "name": "app",
                            "image": "busybox:1.37.0",
                            "imagePullPolicy": "IfNotPresent",
                            "command": ["sh", "-ec", WORK],
                            "volumeMounts": [{"name": "state", "mountPath": "/state"}],
                        }
                    ],
                }
            }
        },
    )
    tasks = {
        n: ex.submit(
            create, "SandboxWarmPool", n, {"sandboxTemplateRef": {"name": "shared"}, "replicas": 1}
        )
        for n in POOLS
    }
    ids = {n: f.result() for n, f in tasks.items()}
    initial = {}
    started = now()
    while now() - started < 130:
        _, pods, members, _ = get()
        initial = {n: member(key, members, pods) for n, key in ids.items()}
        if all(usable(r) and r["restarts"] == 0 for r in initial.values()):
            break
        time.sleep(0.6)
    assert len(initial) == len(POOLS) and all(usable(v) for v in initial.values())
    assert len(set(o["pod"] for o in initial.values())) == len(initial)
    scheduled = {}
    for n, pool in ids.items():
        raw = cond(members[pool], "PodScheduled").get(
            "lastTransitionTime", members[pool]["metadata"]["creationTimestamp"]
        )
        scheduled[n] = now() - (
            time.time() - dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        )
    tasks = {n: ex.submit(inject, n, r["pod_name"]) for n, r in initial.items()}
    injected = {n: f.result() for n, f in tasks.items()}
    zero = max(injected.values())
    log(
        "initial",
        version=os.environ["BUILD"],
        active=len(initial),
        skew=round(zero - min(injected.values()), 3),
    )
    pools = {
        n: dict(
            first=v, group=POOLS[n], schedule=round(scheduled[n], 3), trigger=injected[n], changes=[]
        )
        for n, v in initial.items()
    }
    requests = {}
    submissions = {}
    commands = {}
    stages = set()

    def submit(label, n, v, t):
        key = label + "-" + n
        assert key not in requests
        requests[key] = dict(pool=n, kind=label, requested=t, at_request=v, edges=[])
        submissions[key] = ex.submit(create, "SandboxClaim", key, {"warmPoolRef": {"name": n}})
        log(
            "submit",
            name=key,
            source=v["pod"],
            restarts=v["restarts"],
            ready=v["ready"],
            wait=v["wait"],
        )

    while now() - zero < 495:
        if manager.poll() is not None:
            raise RuntimeError("manager exited")
        items, pods, members, claims = get()
        all_pods = {uid(x) for x in items if x["kind"] == "Pod"}
        all_sbs = {uid(x) for x in items if x["kind"] == "Sandbox"}
        t = now()
        elapsed = t - zero
        for n, group in POOLS.items():
            v = member(ids[n], members, pods)
            p = pools[n]
            orig = initial[n]
            if v:
                change(
                    p["changes"], t, [v["pod"], v["ready"], v["restarts"], v["wait"], v["finished"]]
                )
            if orig["pod"] not in all_pods:
                p.setdefault("initial_pod_gone", t)
            if orig["sb"] not in all_sbs:
                p.setdefault("initial_sb_gone", t)
            if v and v["pod"] != orig["pod"] and usable(v):
                p.setdefault("new_ready", t)
            if group in ("idle", "stable"):
                if elapsed >= 338 and "late-" + n not in requests and usable(v):
                    if group == "stable" or v["pod"] != orig["pod"]:
                        submit("late", n, v, t)
            elif "first-" + n not in requests:
                if should_claim(group, n, v, t - injected[n]):
                    submit("first", n, v, t)
            elif group in ("backoff", "ready") and "next-" + n not in requests:
                first = requests["first-" + n]
                if "result" in first and usable(v) and v["pod"] != orig["pod"]:
                    submit("next", n, v, t)
        for key, record in requests.items():
            task = submissions[key]
            if not task.done():
                continue
            cid = task.result()
            claim = claims.get(cid)
            v = member(cid, members, pods)
            if not claim or not v:
                continue
            state = cond(claim).get("status")
            change(record["edges"], t, state)
            if "bound" not in record:
                record.update(
                    bound=t,
                    bound_member=v,
                    same_sandbox=v["sb"] == record["at_request"]["sb"],
                    same_pod=v["pod"] == record["at_request"]["pod"],
                )
            record.update(last_sample=t, last_member=v, last_ready=state)
            if state == "True" and key not in commands:
                record.update(first_ready=t, ready_member=v)
                commands[key] = ex.submit(probe, v["pod_name"])
            if key in commands and commands[key].done() and "result" not in record:
                record["result"] = commands[key].result()
                log("command", name=key, **record["result"])
        for mark in [65, 130, 305, 335, 365, 430, 480]:
            if elapsed >= mark and mark not in stages:
                stages.add(mark)
                log(
                    "sample",
                    age=elapsed,
                    requested=len(requests),
                    completed=sum("result" in r for r in requests.values()),
                    old_idle=sum(
                        "initial_pod_gone" not in pools[n] for n in POOLS if POOLS[n] == "idle"
                    ),
                    replaced=sum("new_ready" in pools[n] for n in POOLS),
                )
        if (
            elapsed > 365
            and len(requests) == 30
            and all("result" in r for r in requests.values())
            and all(
                "initial_pod_gone" in pools[n] and "initial_sb_gone" in pools[n]
                for n in POOLS
                if POOLS[n] == "idle"
            )
        ):
            break
        if elapsed > 133 and len(requests) < 24:
            log(
                "waiting",
                missing=[
                    n
                    for n, g in POOLS.items()
                    if g not in ("stable", "idle") and "first-" + n not in requests
                ],
            )
            if elapsed > 145:
                break
        time.sleep(0.28 if elapsed < 130 or 335 <= elapsed <= 353 else 1.5)
    for n, row in pools.items():
        log("pool", name=n, **row)
    for n, row in requests.items():
        log("outcome", name=n, **row)
    assert len(requests) == 30 and all("result" in r for r in requests.values()), list(requests)
    for n, row in requests.items():
        if POOLS[row["pool"]] in ("healthy", "recovered", "stable") or row["kind"] != "first":
            assert row["result"]["completed"] and not row["result"]["code"], n
    log("done", claims=len(requests), pools=len(pools), duration=round(now() - zero, 3))


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert sp.check_output(["kubectl", "config", "current-context"], text=True).strip() == "kind-kind"
    with (
        open("/tmp/claim-manager.log", "w") as log_file,
        concurrent.futures.ThreadPoolExecutor(12) as executor,
    ):
        proc = sp.Popen(
            ["/tmp/manager", "--extensions=true", "--leader-elect=false"],
            stdout=log_file,
            stderr=sp.STDOUT,
        )
        try:
            run(executor, proc)
        finally:
            try:
                sp.run(
                    [
                        "kubectl",
                        "delete",
                        "ns",
                        NS,
                        "--ignore-not-found",
                        "--wait=true",
                        "--timeout=120s",
                    ],
                    check=True,
                    timeout=135,
                )
                assert not sp.check_output(
                    ["kubectl", "get", "ns", NS, "--ignore-not-found", "-o", "name"]
                ).strip()
                log("removed", namespace=NS)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=20)
