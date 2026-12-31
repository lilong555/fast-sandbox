"""Compare RollingUpdate inventory, the version handed to a Claim and recovery after rollback."""

from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import os
import time
from probe import (
    api,
    core,
    create,
    ext,
    k8s,
    kube,
    ns,
    owner,
    pod_template,
    ready,
    run,
    stop,
    uid,
    wait,
    write,
)

groups = ("immediate", "settle", "broken", "quiet")
names = {f"{g}-{i}": g for i in range(3) for g in groups}
issued = {}
pool_ids = {}


def template_data(build):
    data = pod_template(build)
    container = data["spec"]["containers"][0]
    container["readinessProbe"] = {
        "exec": {"command": ["sh", "-c", 'test "$BUILD" != broken']},
        "periodSeconds": 1,
        "successThreshold": 1,
        "failureThreshold": 1,
        "timeoutSeconds": 1,
    }
    return data


def change(group, value):
    api(
        ext + "sandboxtemplates/" + group,
        dict(spec=dict(podTemplate=template_data(value))),
        method="PATCH",
    )


def cond(item):
    return next(
        (
            c
            for c in item.get("status", {}).get("conditions", [])
            if c["type"] == "Ready"
        ),
        {},
    )


def elapsed(c):
    if not (ts := c.get("lastTransitionTime")):
        return None
    return round(
        time.time() - datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp(), 3
    )


def snapshot():
    sand = api(core + "sandboxes")["items"]
    pods = {
        owner(p): p
        for p in api(k8s + "pods")["items"]
        if not p["metadata"].get("deletionTimestamp")
    }
    pools = api(ext + "sandboxwarmpools")["items"]
    claims = api(ext + "sandboxclaims")["items"]
    views = {}
    for s in sand:
        if s["metadata"].get("deletionTimestamp"):
            continue
        p = pods.get(uid(s))
        if p is None:
            continue
        container = p["spec"]["containers"][0]
        version = next(e["value"] for e in container["env"] if e["name"] == "BUILD")
        views.setdefault(owner(s), []).append(
            dict(
                version=version,
                sandbox=uid(s),
                pod=uid(p),
                name=p["metadata"]["name"],
                ready=ready(s) and ready(p),
                ready_age=elapsed(cond(s)) if ready(s) else None,
                pod_reason=cond(p).get("reason"),
                restarts=sum(
                    c.get("restartCount", 0)
                    for c in p.get("status", {}).get("containerStatuses", [])
                ),
            )
        )
    owned = {}
    for pool in pools:
        name = pool["metadata"]["name"]
        status = pool.get("status", {})
        assert pool_ids[name] == uid(pool)
        owned[name] = dict(
            updated=status.get("updatedReplicas"),
            updated_ready=status.get("updatedReadyReplicas"),
            replicas=status.get("replicas", 0),
            ready=status.get("readyReplicas", 0),
            seconds=pool["spec"].get("minReadySeconds", 0),
            observed=pool["metadata"]["generation"] == status.get("observedGeneration"),
            members=views.get(uid(pool), []),
        )
    leases = {}
    for c in claims:
        name = c["metadata"]["name"]
        values = views.get(uid(c), [])
        assert len(values) <= 1
        if values:
            leases[name] = dict(
                ready=ready(c),
                reason=cond(c).get("reason"),
                claim=uid(c),
                **{"member": values[0]},
            )
    return owned, leases


def stock(stage):
    pools, _ = snapshot()
    if set(pools) != set(names):
        return
    for name, group in names.items():
        p = pools[name]
        if stage == "start":
            expected = ["a"]
        elif stage == "surge":
            expected = {
                "immediate": ["b"],
                "settle": ["a", "b"],
                "broken": ["a", "broken"],
                "quiet": ["a", "broken"],
            }[group]
        elif stage in ("second", "spare"):
            expected = {
                "immediate": ["b"],
                "settle": ["b"],
                "broken": ["broken"],
                "quiet": ["a", "broken"],
            }[group]
        else:
            expected = ["a" if group in ("broken", "quiet") else "b"]
        actual = sorted(m["version"] for m in p["members"])
        if actual != expected or not p["observed"] or p["replicas"] != len(expected):
            return
        if any(x["ready"] != (x["version"] != "broken") for x in p["members"]):
            return
        counts = p["updated"], p["updated_ready"], p["ready"]
        ok = sum(x != "broken" for x in expected)
        if counts != (1, int("broken" not in expected), ok):
            return
    return pools


def stable(stage):
    pools = wait(lambda: stock(stage), "inventory " + stage)
    write("stock", sample=stage, pools=pools)
    return pools


def allocate(batch, before):
    order = list(names)
    if batch != "third":
        order = [n for n in order if names[n] != "quiet"]
    call_ids = {}
    for name in order:
        key = batch + "-" + name
        call_ids[key] = name
        cid = create("SandboxClaim", key, warmPoolRef=dict(name=name))
        issued[key] = (time.monotonic(), cid)

    def taken():
        _, leases = snapshot()
        if any(k not in leases for k in call_ids):
            return
        for key in call_ids:
            value = leases[key]
            if not value["ready"] and value["member"]["version"] != "broken":
                return
        return leases

    leased = wait(taken, batch + " handoffs")
    for key, name in call_ids.items():
        row = leased[key]
        assert row["claim"] == issued[key][1]
        member = row["member"]
        candidates = before[name]["members"]
        source = next(
            (
                m
                for m in candidates
                if member["pod"] == m["pod"] and member["sandbox"] == m["sandbox"]
            ),
            None,
        )
        write(
            "handoff",
            batch=batch,
            pool=name,
            group=names[name],
            from_pool=bool(source),
            observed_after_s=round(time.monotonic() - issued[key][0], 3),
            held=row,
        )
    return leased


def commands(leases):
    def check(key):
        row = leases[key]
        member = row["member"]
        if not row["ready"]:
            assert member["version"] == "broken"
            return "pending"
        assert member["ready"]
        actual = kube(
            "-n", ns, "exec", member["name"], "-c", "runtime", "--", "printenv", "BUILD"
        )
        assert actual == member["version"]
        return actual

    with ThreadPoolExecutor(max_workers=4) as executor:
        return dict(zip(leases, executor.map(check, leases)))


def test():
    kube("create", "namespace", ns)
    for group in groups:
        create("SandboxTemplate", group, podTemplate=template_data("a"))
    for name, group in names.items():
        pool_ids[name] = create(
            "SandboxWarmPool",
            name,
            sandboxTemplateRef={"name": group},
            replicas=1,
            readinessGracePeriodSeconds=30,
            minReadySeconds=0 if group == "immediate" else 30,
            updateStrategy={
                "type": "RollingUpdate",
                "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
            },
        )
    run("pool")
    initial = stable("start")
    for group in groups:
        change(group, "broken" if group in ("broken", "quiet") else "b")
    stable("surge")
    time.sleep(1.5)
    before = stable("surge")
    first = allocate("first", before)
    write("commands", batch="first", results=commands(first))
    spare = stable("second")
    second = allocate("second", spare)
    stable("spare")
    started = time.monotonic()
    change("broken", "a")
    change("quiet", "a")
    current = stable("rollback")
    write(
        "rolled_back",
        delay_s=round(time.monotonic() - started, 3),
        quiet_pods_preserved=sum(
            current[n]["members"][0]["pod"] == initial[n]["members"][0]["pod"]
            for n in names
            if names[n] == "quiet"
        ),
    )
    third = allocate("third", current)
    write(
        "commands",
        batch="third",
        results=commands({k: v for k, v in third.items() if k.startswith("third-")}),
    )
    stable("replenished")
    stop()
    run("pool")
    time.sleep(6)
    for threshold in (10, 52):
        time.sleep(max(0, threshold - (time.monotonic() - started)))
        inventory = stable("settled")
        _, leases = snapshot()
        assert len(leases) == len(issued) == 30
        assert all(issued[k][1] == leases[k]["claim"] for k in issued)
        write(
            "after_restart",
            elapsed_since_rollback_s=round(time.monotonic() - started, 3),
            results=commands(leases),
            pending={k: v for k, v in leases.items() if not v["ready"]},
            same_second_pods=sum(
                v["member"]["pod"] == leases[k]["member"]["pod"]
                for k, v in second.items()
                if k.startswith("second-broken-")
            ),
            refilled=len(inventory),
        )
    kube("-n", ns, "delete", "sandboxwarmpools,sandboxclaims", "--all", "--wait=false")
    wait(
        lambda: all(
            not api(t)["items"]
            for t in (
                ext + "sandboxclaims",
                ext + "sandboxwarmpools",
                core + "sandboxes",
                k8s + "pods",
            )
        ),
        "owned resources cleared",
    )
    kube("-n", ns, "delete", "sandboxtemplates", "--all", "--timeout=50s")
    stop()
    kube("delete", "namespace", ns, "--timeout=60s")
    write("clean", pools=12, claims=30, stopped=True, namespace_removed=True)


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert kube("config", "current-context") == "kind-kind"
    try:
        test()
    finally:
        stop()
