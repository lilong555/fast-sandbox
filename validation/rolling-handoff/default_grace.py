"""Observe template rollback with default pool grace and independent Claim lifecycles."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import os
import time

import probe
from probe import (
    api,
    create,
    core,
    ext,
    k8s,
    kube,
    ns,
    pod_template,
    run,
    stop,
    wait,
    write,
)
from trial import snapshot, pool_ids

now = time.monotonic
strategies = {"lazy": "OnReplenish", "fresh": "Recreate"}
if os.environ["CONTROLLER"] == "pr":
    strategies["roll"] = "RollingUpdate"
groups = ("held", "busy", "slow", "timed", "stock", "steady")
names = {
    f"{s}-{g}-{i}": (s, g, i) for s in strategies for g in groups for i in range(2)
}
issued = {}
targets = {}
start = None


def template(version):
    obj = pod_template(version)
    c = obj["spec"]["containers"][0]
    c["command"] = [
        "sh",
        "-c",
        'if [ "$BUILD" = slow ]; then sleep 70; touch /tmp/ready; fi; exec sleep 1200',
    ]
    c["readinessProbe"] = {
        "exec": {"command": ["sh", "-c", 'test "$BUILD" = a || test -f /tmp/ready']},
        "periodSeconds": 2,
        "failureThreshold": 1,
        "timeoutSeconds": 1,
    }
    return obj


def update(group, version):
    api(
        ext + "sandboxtemplates/" + group,
        dict(spec=dict(podTemplate=template(version))),
        method="PATCH",
    )


def read():
    if probe.manager.poll() is not None:
        raise RuntimeError("controller stopped")
    return snapshot()


def version(g):
    return "slow" if g == "slow" else "broken"


def is_set(p, expected):
    return (
        p["observed"]
        and p["replicas"] == len(expected)
        and sorted(v["version"] for v in p["members"]) == sorted(expected)
    )


def inventory(stage):
    owned, leases = read()
    if set(owned) != set(names):
        return
    for name, (s, g, i) in names.items():
        p = owned[name]
        if stage == "initial":
            values = ["a"]
        elif stage == "edited":
            values = {"lazy": ["a"], "fresh": [version(g)], "roll": ["a", version(g)]}[
                s
            ]
        elif stage in ("target", "refilled"):
            if g == "stock" and s in ("lazy", "roll"):
                values = ["a"] if s == "lazy" else ["a", version(g)]
            else:
                values = [version(g)]
        if not is_set(p, values):
            return
        if any((m["version"] == "a") != m["ready"] for m in p["members"]):
            return
    return owned, leases


def put(batch, selected, before):
    for name in selected:
        label = batch + "-" + name
        s, g, i = names[name]
        spec = {"warmPoolRef": {"name": name}}
        expiry = None
        if batch == "test" and g == "timed":
            expiry = int(time.time()) + 130
            policy = ["Retain", "DeleteForeground"][i]
            spec["lifecycle"] = {
                "shutdownTime": datetime.fromtimestamp(expiry, timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "shutdownPolicy": policy,
            }
        ident = create("SandboxClaim", label, **spec)
        issued[label] = {
            "uid": ident,
            "at": now(),
            "expires": now() + expiry - time.time() if expiry else None,
        }
        targets[label] = before[name]["members"]


def bound(batch):
    keys = {k for k in issued if k.startswith(batch + "-")}

    def found():
        _, leases = read()
        if not keys <= leases.keys():
            return
        if batch == "seed" and not all(leases[k]["ready"] for k in keys):
            return
        return {k: leases[k] for k in keys}

    leases = wait(found, batch + " adopted")
    for k, v in sorted(leases.items()):
        m = v["member"]
        assert issued[k]["uid"] == v["claim"]
        write(
            "adopted",
            label=k,
            lease=v,
            from_pool=any(
                x["pod"] == m["pod"] and x["sandbox"] == m["sandbox"]
                for x in targets[k]
            ),
            after_s=round(now() - issued[k]["at"], 3),
        )
    return leases


def execute(leases):
    def check(v):
        m = v["member"]
        result = kube(
            "-n", ns, "exec", m["name"], "-c", "runtime", "--", "printenv", "BUILD"
        )
        assert result == m["version"]
        return result

    with ThreadPoolExecutor(4) as ex:
        return dict(zip(leases, ex.map(check, leases.values())))


def phase():
    return round(now() - start, 3)


def detail():
    owned, leases = read()
    claims = api(ext + "sandboxclaims")["items"]
    current = {x["metadata"]["name"]: x for x in claims}
    summary = {}
    for label, info in sorted(issued.items()):
        if label.startswith("seed-"):
            continue
        obj = current.get(label)
        row = leases.get(label)
        if obj:
            assert obj["metadata"]["uid"] == info["uid"]
        if row:
            m = row["member"]
            st = dict(
                ready=row["ready"],
                reason=row["reason"],
                pod=m["pod"],
                sandbox=m["sandbox"],
                version=m["version"],
                restarts=m["restarts"],
            )
        else:
            condition = next(
                (
                    x
                    for x in (obj or {}).get("status", {}).get("conditions", [])
                    if x["type"] == "Ready"
                ),
                {},
            )
            st = dict(
                ready=False,
                reason=condition.get("reason") if obj else "Removed",
                pod=None,
            )
        summary[label] = st
    return owned, leases, summary


def observe(last):
    owned, leases, summary = detail()
    for label, v in sorted(summary.items()):
        if last.get(label) != v:
            t = issued[label]
            write(
                "claim",
                label=label,
                since_rollback_s=phase(),
                after_issue_s=round(now() - t["at"], 3),
                since_expiry_s=round(now() - t["expires"], 3) if t["expires"] else None,
                value=v,
            )
            last[label] = v
    for name, p in sorted(owned.items()):
        state = sorted(
            [m["version"], m["ready"], m["pod"], m["sandbox"], m["restarts"]]
            for m in p["members"]
        )
        if last.get(name) != state:
            write("pool", name=name, since_rollback_s=phase(), members=state)
            last[name] = state
    return owned, leases, summary


def setup():
    kube("create", "namespace", ns)
    for g in groups:
        create("SandboxTemplate", g, podTemplate=template("a"))
    for name, (s, g, i) in names.items():
        strategy = {"type": strategies[s]}
        if s == "roll":
            strategy["rollingUpdate"] = {"maxSurge": 1, "maxUnavailable": 0}
        pool_ids[name] = create(
            "SandboxWarmPool",
            name,
            sandboxTemplateRef={"name": g},
            replicas=1,
            updateStrategy=strategy,
        )
    assert all(
        "readinessGracePeriodSeconds" not in o["spec"]
        for o in api(ext + "sandboxwarmpools")["items"]
    )
    run("pool")
    initial, _ = wait(lambda: inventory("initial"), "original Ready")
    write("initial", pools=initial)
    for g in groups:
        update(g, version(g))
    edited, _ = wait(lambda: inventory("edited"), "new templates observed")
    write("edited", pools=edited)
    seeds = [
        n for n, (s, g, i) in names.items() if s in ("lazy", "roll") and g != "stock"
    ]
    put("seed", seeds, edited)
    confirmed = bound("seed")
    assert all(v["member"]["version"] == "a" for v in confirmed.values())
    for name in confirmed:
        api(ext + "sandboxclaims/" + name, method="DELETE")
    wait(lambda: not api(ext + "sandboxclaims")["items"], "seed handoff removal")
    first, _ = wait(lambda: inventory("target"), "non-ready targets")
    write("before", pools=first)
    all_started = now()
    for i, offset in enumerate((2, 12)):
        time.sleep(max(0, all_started + offset - now()))
        selected = [
            n
            for n, (s, g, o) in names.items()
            if g not in ("stock", "steady") and o == i
        ]
        put("test", selected, first)
    bound("test")
    refill, _ = wait(lambda: inventory("refilled"), "waiting for standby replacement")
    write("refilled", pools=refill)


def experiment():
    global start
    setup()
    start = now()
    for g in groups:
        if g != "steady":
            update(g, "a")
    write(
        "reset",
        submitted_s=phase(),
        timed={
            k: round(v["expires"] - start, 3) for k, v in issued.items() if v["expires"]
        },
    )
    last = {}
    busy = False
    thresholds = [10, 90, 150, 300, 405, 470]
    while thresholds:
        owned, leases, summary = observe(last)
        if not busy and phase() >= 5:
            put("next", [n for n, (s, g, i) in names.items() if g == "busy"], owned)
            busy = True
            bound("next")
            write("followup", since_rollback_s=phase())
        if phase() >= thresholds[0]:
            write(
                "audit",
                since_rollback_s=phase(),
                point=thresholds.pop(0),
                claims=summary,
                pools=owned,
            )
        if thresholds:
            time.sleep(0.4 if phase() < 12 else 2.25 if phase() < 160 else 4)
    working = {k: v for k, v in leases.items() if v["ready"]}
    write(
        "commands",
        results=execute(working),
        pending=[k for k, v in leases.items() if not v["ready"]],
    )
    restored = [
        n
        for n, (s, g, i) in names.items()
        if g != "steady"
        and any(m["ready"] and m["version"] == "a" for m in owned[n]["members"])
    ]
    put("final", restored, owned)
    final = bound("final")
    _, final_leases = read()
    working = {k: v for k, v in final_leases.items() if k in final and v["ready"]}
    write("final_commands", expected=len(restored), results=execute(working))
    kube("-n", ns, "delete", "sandboxwarmpools,sandboxclaims", "--all", "--wait=false")
    wait(
        lambda: all(
            not api(k)["items"]
            for k in (
                ext + "sandboxclaims",
                ext + "sandboxwarmpools",
                core + "sandboxes",
                k8s + "pods",
            )
        ),
        "pool, claim, sandbox and pod removal",
    )
    kube("-n", ns, "delete", "sandboxtemplates", "--all", "--timeout=50s")
    stop()
    kube("delete", "namespace", ns, "--timeout=60s")
    write("clean", issued=len(issued), pools=len(names), namespace_removed=True)


if __name__ == "__main__":
    assert (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and kube("config", "current-context") == "kind-kind"
    )
    assert os.environ["CONTROLLER"] in ("pr", "main")
    try:
        experiment()
    except Exception:
        if (Path(os.environ["RUNNER_TEMP"]) / "pool.log").exists():
            print((Path(os.environ["RUNNER_TEMP"]) / "pool.log").read_text()[-2000:])
        raise
    finally:
        stop()
