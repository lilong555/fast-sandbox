"""Observe pool inventory and template identity across live edits and controller restarts."""

from pathlib import Path
import http.client
import json
import os
import subprocess
import time

ns = "observed-template"
core = "/apis/agents.x-k8s.io/v1beta1/namespaces/" + ns + "/"
ext = "/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/" + ns + "/"
k8s = "/api/v1/namespaces/" + ns + "/"
pools = ext + "sandboxwarmpools/"
template = ext + "sandboxtemplates/template"
root = Path(os.environ["RUNNER_TEMP"])
started = time.monotonic()
manager = None
strategies = {"lazy": "OnReplenish", "fresh": "Recreate", "roll": "RollingUpdate"}
keys = ("updatedReplicas", "updatedReadyReplicas")


def write(stage, **kwargs):
    print(
        "FRESH",
        json.dumps(
            dict(stage=stage, seconds=round(time.monotonic() - started, 3), **kwargs), sort_keys=True
        ),
        flush=True,
    )


def kube(*args):
    return subprocess.check_output(["kubectl", *args], text=True, timeout=100).strip()


def api(path, payload=None, method="GET", expect=None):
    deadline = time.monotonic() + 30
    while True:
        try:
            return request(path, payload, method, expect)
        except RuntimeError as err:
            if (
                method != "GET"
                or err.args != ((method, path, 429, "storage is (re)initializing"),)
                or time.monotonic() >= deadline
            ):
                raise
            write("storage-initializing", path=path)
            time.sleep(0.4)


def request(path, payload, method, expect):
    conn = http.client.HTTPConnection("127.0.0.1", 18009, timeout=20)
    mime = "application/merge-patch+json" if method == "PATCH" else "application/json"
    try:
        conn.request(
            method, path, json.dumps(payload) if payload is not None else None, {"Content-Type": mime}
        )
        response = conn.getresponse()
        result = json.loads(response.read())
        if expect:
            assert response.status == expect, (response.status, result.get("message"))
        elif not 200 <= response.status < 300:
            raise RuntimeError((method, path, response.status, result.get("message", "")[:240]))
        return result
    finally:
        conn.close()


def wait(fn, purpose):
    end = time.monotonic() + 100
    while time.monotonic() < end:
        if manager and manager.poll() is not None:
            raise RuntimeError("controller stopped")
        x = fn()
        if x:
            return x
        time.sleep(0.15)
    for wp in api(ext + "sandboxwarmpools")["items"]:
        print(wp["metadata"]["name"], wp["metadata"]["generation"], wp.get("status"))
    raise RuntimeError("timeout at " + purpose)


def stop():
    global manager
    if manager:
        manager.terminate()
        manager.wait(40)
    manager = None


def run(binary):
    global manager
    assert manager is None
    with (root / (binary + ".log")).open("a") as f:
        manager = subprocess.Popen(
            [str(root / binary), "--extensions=true", "--leader-elect=false"],
            stdout=f,
            stderr=subprocess.STDOUT,
        )
    write("controller", binary=binary)


def uid(obj):
    return obj["metadata"]["uid"]


def owner(obj):
    return next((r["uid"] for r in obj["metadata"].get("ownerReferences", []) if r.get("controller")), None)


def ready(obj):
    return not obj["metadata"].get("deletionTimestamp") and any(
        c["type"] == "Ready" and c["status"] == "True" for c in obj.get("status", {}).get("conditions", [])
    )


def create(kind, name, **spec):
    return uid(
        api(
            ext + kind.lower() + "s",
            dict(
                apiVersion="extensions.agents.x-k8s.io/v1beta1",
                metadata=dict(namespace=ns, name=name),
                kind=kind,
                spec=spec,
            ),
            method="POST",
        )
    )


def pod_template(version):
    return dict(
        spec=dict(
            terminationGracePeriodSeconds=1,
            automountServiceAccountToken=False,
            dnsPolicy="ClusterFirst",
            containers=[
                dict(
                    name="runtime",
                    image="busybox:1.37.0",
                    imagePullPolicy="IfNotPresent",
                    env=[dict(name="BUILD", value=version)],
                    command=["sh", "-c", "exec sleep 1200"],
                )
            ],
        )
    )


def rv(obj):
    return obj["metadata"]["resourceVersion"]


def generation(obj):
    return obj["metadata"]["generation"]


def inventory():
    return {
        o["metadata"]["name"]: o
        for o in api(pools.rstrip("/"))["items"]
        if o["metadata"]["name"] in strategies
    }


def count(o):
    return [o.get("status", {}).get(k) for k in keys]


def current(o):
    return generation(o) == o.get("status", {}).get("observedGeneration")


def build(p):
    return next(v["value"] for v in p["spec"]["containers"][0]["env"] if v["name"] == "BUILD")


def stable(wanted, lazy=None):
    stock = inventory()
    if stock.keys() != strategies.keys():
        return
    sandboxes = api(core + "sandboxes")["items"]
    pods = {owner(p): p for p in api(k8s + "pods")["items"] if ready(p)}
    found = {}
    for name, pool in stock.items():
        old = name == "lazy" and lazy is not None
        expected = lazy if old else wanted
        members = [s for s in sandboxes if owner(s) == uid(pool)]
        if len(members) != 1 or not ready(members[0]):
            return
        s = members[0]
        p = pods.get(uid(s))
        if not p or build(p) != expected or not current(pool):
            return
        if (
            pool["status"].get("readyReplicas") != 1
            or pool["status"].get("replicas") != 1
            or count(pool) != ([0, 0] if old else [1, 1])
        ):
            return
        cond = next(c for c in s["status"]["conditions"] if c["type"] == "Ready")
        if cond.get("observedGeneration") != generation(s):
            return
        found[name] = dict(
            version=build(p),
            member=uid(s),
            pod=uid(p),
            counts=count(pool),
            pool_generation=generation(pool),
            ready_generation=cond["observedGeneration"],
        )
    return found


def user_check(version, previously, number):
    claims = {n: create("SandboxClaim", f"take-{n}-{number}", warmPoolRef=dict(name=n)) for n in strategies}

    def leased():
        live = {uid(c) for c in api(ext + "sandboxclaims")["items"] if ready(c)}
        if not set(claims.values()).issubset(live):
            return
        sbs = {owner(s): s for s in api(core + "sandboxes")["items"] if ready(s)}
        pods = {owner(p): p for p in api(k8s + "pods")["items"] if ready(p)}
        if all(i in sbs and uid(sbs[i]) in pods for i in claims.values()):
            return {n: pods[uid(sbs[i])] for n, i in claims.items()}

    served = wait(leased, "assigned pods")
    for name, p in served.items():
        value = kube("-n", ns, "exec", p["metadata"]["name"], "-c", "runtime", "--", "printenv", "BUILD")
        assert value == build(p) == previously[name]["version"]
        assert uid(p) == previously[name]["pod"]
        write("command", pool=name, trial=number, version=value, original_pod=True)
    new = wait(lambda: stable(version), "all pools refilled")
    assert all(new[n]["pod"] != previously[n]["pod"] for n in strategies)
    kube("-n", ns, "delete", "sandboxclaims", "--all", "--wait=false")
    wait(
        lambda: (
            not api(ext + "sandboxclaims")["items"]
            and len(api(core + "sandboxes")["items"]) == 3
            and len(api(k8s + "pods")["items"]) == 3
        ),
        "claimed resources removed",
    )
    return new


def elapsed(t):
    return round((time.monotonic() - t) * 1000, 3)


def observe_change(num, previous, wanted, mode):
    if mode != "active":
        stop()
    old = api(template)
    current_set = wait(lambda: stable(previous), "initial capacity")
    before = inventory()
    if mode == "recreate":
        kube("-n", ns, "delete", "sandboxtemplate", "template", "--timeout=25s")
        create("SandboxTemplate", "template", podTemplate=pod_template(wanted))
        new = api(template)
        assert uid(new) != uid(old) and generation(new) == generation(old) == 1
    else:
        new = api(template, dict(spec=dict(podTemplate=pod_template(wanted))), method="PATCH")
        assert uid(new) == uid(old) and generation(new) == generation(old) + 1
    start = time.monotonic()
    observations = []
    for offset in [0, 0.01, 0.05, 0.25, 1] if mode == "active" else [0, 1, 6]:
        delay = start + offset - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        t = elapsed(start)
        pools_now = inventory()
        end = elapsed(start)
        assert all(
            uid(v) == uid(before[k]) and generation(v) == generation(before[k]) for k, v in pools_now.items()
        )
        values = {
            n: dict(counts=count(p), observed=current(p), same_rv=rv(p) == rv(before[n]))
            for n, p in pools_now.items()
        }
        observations.append(dict(target_ms=int(offset * 1000), start_ms=t, end_ms=end, pools=values))
    write(
        "window",
        trial=num,
        mode=mode,
        old=previous,
        new=wanted,
        same_source_uid=uid(old) == uid(new),
        generation=[generation(old), generation(new)],
        samples=observations,
    )
    if mode != "active":
        assert all(
            q["counts"] == [1, 1] and q["observed"] and q["same_rv"]
            for o in observations
            for q in o["pools"].values()
        )
        run("pool")
    resumed = time.monotonic()
    final = wait(lambda: stable(wanted, previous), "version and inventory by strategy")
    assert [k for k in strategies if final[k]["pod"] == current_set[k]["pod"]] == ["lazy"]
    write(
        "settled",
        trial=num,
        mode=mode,
        from_change_ms=elapsed(start),
        from_poll_or_restart_ms=elapsed(resumed),
        pools=final,
    )
    warm = user_check(wanted, final, num)
    write("refill", trial=num, pools=warm)


def guarded_writes():
    # A separate zero-slot pool has no operator or application traffic.
    assert manager is None
    path = pools + "control"

    def make():
        create("SandboxWarmPool", "control", replicas=0, sandboxTemplateRef=dict(name="template"))
        return api(path)

    def patch(base, value, expect=None):
        doc = dict(metadata=dict(resourceVersion=rv(base)), status={k: value for k in keys})
        return api(path + "/status", doc, method="PATCH", expect=expect)

    base = make()
    zero = patch(base, 0)
    assert count(zero) == [0, 0] and generation(zero) == generation(base)
    assert patch(base, None, 409)["reason"] == "Conflict"
    assert count(api(path)) == [0, 0]
    assert patch(zero, -1, 422)["reason"] == "Invalid"
    # Only the referenced object changes. Pool optimistic locking covers pool writes.
    old_source = api(template)
    new_source = api(template, dict(spec=dict(podTemplate=pod_template("changed"))), method="PATCH")
    assert generation(old_source) != generation(new_source) and rv(api(path)) == rv(zero)
    omitted = patch(zero, None)
    assert all(k not in omitted.get("status", {}) for k in keys)
    assert omitted["spec"] == zero["spec"] and generation(omitted) == generation(zero)
    kube("-n", ns, "delete", "sandboxwarmpool", "control", "--timeout=30s")
    other = make()
    assert uid(other) != uid(zero)
    assert patch(omitted, 0, 409)["reason"] == "Conflict"
    assert all(k not in api(path).get("status", {}) for k in keys)
    write(
        "status",
        pool_write=409,
        template_only="accepted",
        same_name_new_pool=409,
        negative_count=422,
        omitted=True,
        explicit_zero=True,
        unchanged_spec=True,
    )


def test():
    kube("create", "namespace", ns)
    create("SandboxTemplate", "template", podTemplate=pod_template("v0"))
    for name, strategy in strategies.items():
        create(
            "SandboxWarmPool",
            name,
            replicas=1,
            sandboxTemplateRef=dict(name="template"),
            updateStrategy=dict(type=strategy),
        )
    run("pool")
    wait(lambda: stable("v0"), "initial stock")
    for i, mode in enumerate(["recreate", "paused"] + ["active"] * 8):
        observe_change(i, f"v{i}", f"v{i + 1}", mode)
    kube("-n", ns, "delete", "sandboxwarmpools", "--all", "--wait=false")
    wait(
        lambda: all(
            not api(p)["items"]
            for p in (ext + "sandboxclaims", ext + "sandboxwarmpools", core + "sandboxes", k8s + "pods")
        ),
        "all workloads deleted",
    )
    stop()
    guarded_writes()
    kube("-n", ns, "delete", "sandboxwarmpools,sandboxtemplates", "--all", "--timeout=40s")
    kube("delete", "namespace", ns, "--timeout=60s")
    write("clean", pools=3, claims=30, stopped=True, namespace_removed=True)


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true" and kube("config", "current-context") == "kind-kind"
    try:
        test()
    finally:
        stop()
