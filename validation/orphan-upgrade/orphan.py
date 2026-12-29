"""Check adopted Pods, DNS defaults and capacity through an upgrade with orphaned stock."""
import http.client
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(os.environ["RUNNER_TEMP"])
EXT = "/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/"
CORE = "/apis/agents.x-k8s.io/v1beta1/namespaces/"
PODS = "/api/v1/namespaces/"
FINALIZER = "test.example.com/wait"
clock = time.monotonic
manager = None


def emit(stage, **values):
    print("ORPHAN", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


def api(path, body=None, method=None):
    conn = http.client.HTTPConnection("127.0.0.1", 18009, timeout=25)
    try:
        mime = "application/merge-patch+json" if method == "PATCH" else "application/json"
        conn.request(method or ("GET" if body is None else "POST"), path,
                     None if body is None else json.dumps(body), {"Content-Type": mime})
        response = conn.getresponse()
        result = json.loads(response.read())
        if not 200 <= response.status < 300:
            raise RuntimeError((path, response.status, result.get("message", "")[:300]))
        return result
    finally:
        conn.close()


def kube(*args):
    return subprocess.check_output(["kubectl", *args], timeout=85, text=True).strip()


def wait(fn, purpose, limit=120):
    end = clock() + limit
    while clock() < end:
        if manager and manager.poll() is not None:
            raise RuntimeError("controller stopped")
        item = fn()
        if item:
            return item
        time.sleep(.25)
    raise RuntimeError("timed out waiting for " + purpose)


def uid(obj):
    return obj["metadata"]["uid"]


def owner(obj):
    return next((r["uid"] for r in obj["metadata"].get("ownerReferences", []) if r.get("controller")), None)


def ready(obj):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in obj.get("status", {}).get("conditions", [])) and not obj["metadata"].get("deletionTimestamp")


def version(obj):
    return obj["spec"]["podTemplate"]["spec"]["containers"][0]["env"][0]["value"]


class Scenario:
    def __init__(self, build, label, strategy, early=False, same=False, held=False):
        self.dns_case = label.startswith("dns")
        self.build = build
        self.ns = build + "-" + label
        self.strategy = strategy
        self.early, self.same, self.held = early, same, held
        self.ctrl = self.claim = None
        self.n = 1 if held else 2
        self.peak = 0
        self.previous = None
        self.released = self.resume = None
        self.excess = 1 if strategy == "RollingUpdate" else 0
        self.idle = set()
        self.details = dict(namespace=self.ns, strategy=strategy, early=early, unchanged=same,
                            finalizer=held, replicas=self.n, max_surge=self.excess)

    def create(self, kind, name, spec):
        obj = dict(apiVersion="extensions.agents.x-k8s.io/v1beta1", kind=kind,
                   metadata=dict(name=name, namespace=self.ns), spec=spec)
        return uid(api(EXT + self.ns + "/" + kind.lower() + "s", obj))

    def objects(self, kind="sandboxes", group=CORE):
        return api(group + self.ns + "/" + kind)["items"]

    def template(self, v):
        enabled = self.dns_case and v=="new"
        if self.dns_case: v="old"
        app = dict(name="runtime", image="busybox:1.37.0", imagePullPolicy="IfNotPresent",
                   command=["sh", "-c", "exec sleep 2100"], env=[dict(name="VERSION_SERVING", value=v)])
        pod = dict(containers=[app], terminationGracePeriodSeconds=1)
        if self.dns_case: pod.update(automountServiceAccountToken=False)
        spec = dict(podTemplate=dict(spec=pod))
        if enabled: spec.update(networkPolicy=dict(egress=[{}]))
        self.create("SandboxTemplate", "agent", spec)

    def pool(self):
        policy = dict(type=self.strategy if self.ctrl or not self.excess else "OnReplenish")
        if self.excess and self.ctrl:
            policy.update(rollingUpdate=dict(maxSurge=self.excess, maxUnavailable=0))
        self.ctrl = self.create("SandboxWarmPool", "agents", dict(replicas=self.n,
                                 sandboxTemplateRef=dict(name="agent"), updateStrategy=policy))

    def ask(self):
        self.claim = self.create("SandboxClaim", "client", dict(warmPoolRef=dict(name="agents")))

    def snapshot(self):
        s = api(EXT + self.ns + "/sandboxwarmpools/agents").get("status", {})
        members = self.objects()
        pool = [m for m in members if owner(m) == self.ctrl]
        pending = [m for m in members if owner(m) is None]
        clients = [m for m in members if self.claim and owner(m) == self.claim]
        cap = len(pool) + len(pending)
        self.peak = max(self.peak, cap)
        claims = self.objects("sandboxclaims", EXT) if self.claim else []
        observed = dict(count=cap, orphan=len(pending), total=len(pool), ready=s.get("readyReplicas", 0),
                        generation=s.get("observedGeneration", 0),
                        updated=s.get("updatedReplicas"), updated_ready=s.get("updatedReadyReplicas"),
                        old=sum(version(m) == "old" for m in pool), ready_owned=sum(ready(m) for m in pool),
                        deleting=sum(bool(m["metadata"].get("deletionTimestamp")) for m in pool+pending),
                        claimed=[version(m) for m in clients],
                        claim_ready=len(claims) == 1 and ready(claims[0]))
        if observed != self.previous:
            emit("observation", ns=self.ns, seconds=round(clock()-start, 3), **observed)
            self.previous = observed
        return observed

    def full(self):
        row = self.snapshot()
        return row["generation"] == 1 and row["ready"] == row["ready_owned"] == row["total"] == row["count"] == self.n and not row["deleting"]

    def boot(self):
        kube("create", "ns", self.ns)
        self.template("old")
        self.pool()

    def make_orphans(self):
        old = self.objects()
        self.details["initial_labels"] = sorted(m["metadata"]["labels"]["agents.x-k8s.io/sandbox-template-hash"] for m in old)
        self.details["initial_dns"] = sorted(p["spec"]["dnsPolicy"] for p in self.objects("pods",PODS))
        self.original = {uid(m): m["metadata"]["name"] for m in self.objects() if owner(m) == self.ctrl}
        self.first_pods = {owner(p): uid(p) for p in self.objects("pods", PODS) if ready(p)}
        assert len(self.original) == self.n and self.original.keys() == self.first_pods.keys()
        original = self.ctrl
        kube("-n", self.ns, "delete", "sandboxwarmpool", "agents", "--cascade=orphan", "--timeout=60s")
        wait(lambda: len(self.objects()) == self.n and all(owner(m) is None for m in self.objects()), self.ns+" orphans")
        kube("-n", self.ns, "delete", "sandboxtemplate", "agent", "--timeout=30s")
        if self.held:
            self.path = CORE + self.ns + "/sandboxes/" + next(iter(self.original.values()))
            old = api(self.path)["metadata"]
            api(self.path, dict(metadata=dict(resourceVersion=old["resourceVersion"],
                finalizers=old.get("finalizers", []) + [FINALIZER])), "PATCH")
        self.pool()
        assert self.ctrl != original

        self.details["old_uid"] = original
        self.details["new_uid"] = self.ctrl

    def observed_missing(self):
        row = self.snapshot()
        return row["generation"] == 1 and row["count"] == self.n

    def release(self):
        data = api(self.path)["metadata"]
        assert FINALIZER in data["finalizers"] and data.get("deletionTimestamp")
        api(self.path, dict(metadata=dict(resourceVersion=data["resourceVersion"],
            finalizers=[item for item in data["finalizers"] if item != FINALIZER])), "PATCH")
        self.released = clock()

    def recovered(self):
        good = self.full() and self.previous["updated"] is not None
        if self.strategy in ("RollingUpdate", "Recreate"):
            good = good and self.previous["updated_ready"] == self.n
        if self.released and good and self.resume is None:
            self.resume = round(clock() - self.released, 3)
        return good and (not self.claim or self.previous["claim_ready"])

    def check(self):
        rows = self.objects()
        self.snapshot()
        client, = [m for m in rows if owner(m) == self.claim]
        pod, = [p for p in self.objects("pods", PODS) if owner(p) == uid(client) and ready(p)]
        runtime = kube("-n", self.ns, "exec", pod["metadata"]["name"], "-c", "runtime", "--", "printenv", "VERSION_SERVING")
        assert runtime == version(client)
        hosts = kube("-n", self.ns, "exec", pod["metadata"]["name"], "-c", "runtime", "--", "cat", "/etc/resolv.conf")
        self.details.update(dns=pod["spec"]["dnsPolicy"], service_search="svc.cluster.local" in hosts)
        self.details.update(peak=self.peak, original_sandbox=uid(client) in self.original,
                            original_pod=uid(pod) == self.first_pods.get(uid(client)), runtime=runtime,
                            final=self.previous, post_release_s=self.resume)
        emit("result", **self.details)
        assert self.peak <= self.n + self.excess
        if self.build == "combined":
            assert runtime == ("old" if self.same or self.dns_case else "new")
            if self.dns_case:
                assert self.details["dns"] == ("None" if self.same else "ClusterFirst")
                assert self.details["service_search"] == (not self.same)
            assert self.details["original_pod"] == self.same
            assert self.previous["updated_ready"] == self.n
            assert self.previous["old"] == (self.n if self.same or self.dns_case else 0)

    def clean(self):
        kube("-n", self.ns, "delete", "sandboxwarmpools,sandboxclaims", "--all", "--wait=false")
        wait(lambda: all(not self.objects(k, g) for k, g in [
             ("sandboxclaims", EXT), ("sandboxwarmpools", EXT), ("sandboxes", CORE), ("pods", PODS)]), self.ns+" cleanup")
        kube("-n", self.ns, "delete", "sandboxtemplates", "--all", "--timeout=45s")
        kube("delete", "ns", self.ns, "--wait=false")
        emit("clean", ns=self.ns)


def stop():
    global manager
    if manager and manager.poll() is None:
        manager.terminate()
        manager.wait(35)
    manager = None


def trial(build):
    global manager, start
    start = clock()
    log = ROOT / (build+".log")
    def run(binary=build):
        global manager
        with log.open("a") as output:
            manager = subprocess.Popen([str(ROOT / binary), "--extensions=true", "--leader-elect=false"],
                                       stdout=output, stderr=subprocess.STDOUT)
    cases = [Scenario(build, "replenish", "OnReplenish"), Scenario(build, "rolling", "RollingUpdate"),
             Scenario(build, "recreate", "Recreate"), Scenario(build, "same", "OnReplenish", same=True),
             Scenario(build, "request", "OnReplenish", early=True),
             Scenario(build, "requestroll", "RollingUpdate", early=True),
             Scenario(build, "dnsstrict", "Recreate"),
             Scenario(build, "dnsroll", "RollingUpdate"),
             Scenario(build, "dnsnew", "OnReplenish", early=True),
             Scenario(build, "dnssame", "OnReplenish", same=True)]
    if build == "combined":
        cases.extend([Scenario(build, "held", "OnReplenish", held=True),
                      Scenario(build, "heldroll", "RollingUpdate", held=True)])
    def every(predicate):
        return all([predicate(c) for c in cases])
    run("previous")
    try:
        for c in cases:
            c.boot()
        wait(lambda: every(Scenario.full), "seed warm members")
        stop()
        kube("apply","--server-side","--force-conflicts","-f","k8s/crds/")
        for c in cases:
            c.make_orphans()
        run()
        wait(lambda: every(Scenario.observed_missing), "new pool observed")
        time.sleep(3)
        for c in cases:
            if c.early:
                c.ask()
        until = clock() + 8
        while clock() < until:
            every(Scenario.snapshot)
            time.sleep(.5)
        for c in cases:
            c.details["missing"] = c.snapshot()
            if build == "combined":
                assert c.previous["orphan"] == c.n and not c.previous["total"] and not c.previous["claim_ready"] and not c.previous["claimed"]
                assert c.previous["updated"] is None and c.previous["updated_ready"] is None
            c.template("old" if c.same else "new")
        if build == "combined":
            wait(lambda: every(lambda c: not c.held or c.snapshot()["deleting"] == 1), "held deletion")
            held_start = clock()
            while clock()-held_start < 23:
                for c in cases:
                    row = c.snapshot()
                    if c.held:
                        assert row["orphan"] == 1 and not row["ready"] and row["count"] == 1
                time.sleep(.4)
            for c in cases:
                if c.held:
                    c.details["held_s"] = round(clock()-held_start, 3)
                    c.release()
        wait(lambda: every(Scenario.recovered), "settled before restart", 150)
        for c in cases:
            c.details["before_restart"] = c.snapshot()
        stop()
        run()
        time.sleep(7)
        wait(lambda: every(Scenario.recovered), "stable after restart")
        for c in cases:
            c.details["after_restart"] = c.snapshot()
            if not c.claim:
                c.ask()
        wait(lambda: every(Scenario.recovered), "first claim after restart and full refill", 150)
        for c in cases:
            c.check()
        for c in cases:
            c.clean()
        wait(lambda: all(not kube("get","namespace",c.ns,"--ignore-not-found","-o","name") for c in cases), "namespaces gone",90)
        emit("clean-build", build=build, namespaces=len(cases))
    except Exception:
        print(log.read_text(errors="replace")[-1800:])
        raise
    finally:
        stop()


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true" and kube("config", "current-context") == "kind-kind"
    for build in ("pair", "combined"):
        trial(build)
