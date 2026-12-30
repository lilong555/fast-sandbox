"""Measure warm capacity and Claim latency on restart and upgrade."""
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
LABEL = "agents.x-k8s.io/sandbox-template-hash"
clock = time.monotonic
manager = None


def emit(stage, **values):
    print("STOCK", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


def api(path, body=None, method=None):
    conn = http.client.HTTPConnection("127.0.0.1", 18009, timeout=25)
    try:
        mime = "application/merge-patch+json" if method == "PATCH" else "application/json"
        conn.request(method or ("GET" if body is None else "POST"), path,
                     None if body is None else json.dumps(body), {"Content-Type": mime})
        response = conn.getresponse()
        raw=response.read()
        if not raw.startswith(b'{'):
            raise RuntimeError((path,response.status,raw[:200]))
        result = json.loads(raw)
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


def stop():
    global manager
    if manager and manager.poll() is None:
        manager.terminate()
        manager.wait(35)
    manager = None


def run(build):
    global manager
    with (ROOT / (build + ".log")).open("a") as log:
        manager = subprocess.Popen([str(ROOT / build), "--extensions=true", "--leader-elect=false"],
                                   stdout=log, stderr=subprocess.STDOUT)


from concurrent.futures import ThreadPoolExecutor

variants = ("always", "absent", "later")
pools = ("idle", "busy")
launch = "agents.x-k8s.io/launch-type"


def injected(spec):
    return any(t.get("key") == "admission.example.org/pool" for t in spec.get("tolerations", []))


class Group:
    def __init__(self, scenario, version):
        self.scenario = scenario
        self.build = version
        self.ns = f"admission-{version}-{scenario}"
        self.ids, self.claims, self.times, self.outcome = {}, {}, {}, {}
        self.last = None
        self.baseline = {}

    def create(self, kind, name, spec):
        return uid(api(EXT+self.ns+"/"+kind.lower()+"s", dict(apiVersion="extensions.agents.x-k8s.io/v1beta1",
              kind=kind, metadata=dict(name=name, namespace=self.ns), spec=spec)))

    def listing(self, group, name):
        return api(group+self.ns+"/"+name)["items"]

    def activate(self):
        kube("label", "namespace", self.ns, "test.example.org/inject=true")

        def preview():
            check = dict(apiVersion="agents.x-k8s.io/v1beta1", kind="Sandbox", metadata=dict(name="preview", namespace=self.ns),
                         spec=dict(podTemplate=dict(spec=dict(containers=[dict(name="runtime", image="busybox:1.37.0")]))))
            s = api(CORE+self.ns+"/sandboxes?dryRun=All", check)
            return injected(s["spec"]["podTemplate"]["spec"])

        wait(preview, "active admission", 35)

    def provision(self):
        kube("create", "namespace", self.ns)
        if self.scenario == "always":
            self.activate()
        app = dict(name="runtime", image="busybox:1.37.0", imagePullPolicy="IfNotPresent",
                   command=["sh", "-c", "sleep 4; touch /tmp/available; exec sleep 1200"],
                   readinessProbe={"exec": {"command": ["test", "-e", "/tmp/available"]}, "periodSeconds": 1})
        spec = dict(containers=[app], automountServiceAccountToken=False, terminationGracePeriodSeconds=1)
        self.create("SandboxTemplate", "agent", dict(podTemplate=dict(spec=spec), networkPolicy=dict(egress=[{}])))
        for name in pools:
            self.ids[name] = self.create("SandboxWarmPool", name, dict(replicas=1,
                        sandboxTemplateRef=dict(name="agent"), updateStrategy=dict(type="Recreate")))

    def view(self):
        sbs = self.listing(CORE, "sandboxes")
        children = {owner(p): p for p in self.listing(PODS, "pods") if ready(p)}
        inventory = {}
        for name, pool in self.ids.items():
            live = [s for s in sbs if owner(s)==pool and ready(s) and uid(s) in children]
            assert len(live) <= 1
            if not live:
                inventory[name] = None
                continue
            sb = live[0]
            pod = children[uid(sb)]
            assert pod["spec"]["dnsPolicy"] == "ClusterFirst"
            assert injected(sb["spec"]["podTemplate"]["spec"]) == injected(pod["spec"])
            inventory[name] = dict(pod=uid(pod), hash=sb["metadata"]["labels"][LABEL], injected=injected(pod["spec"]))
        return inventory, sbs, children

    def observe(self, t0, phase):
        stock, members, children = self.view()
        if self.last != stock:
            emit("capacity", ns=self.ns, phase=phase, at=round(clock()-t0,3), stock=stock)
            self.last = stock
        if self.claims.keys() != self.outcome.keys():
            claims = {uid(m):m for m in self.listing(EXT, "sandboxclaims") if ready(m)}
            for name, cid in self.claims.items():
                if name in self.outcome or cid not in claims:
                    continue
                sb = next((m for m in members if owner(m)==cid and ready(m) and uid(m) in children), None)
                if not sb:
                    continue
                pod = children[uid(sb)]
                self.outcome[name] = dict(wait_s=round(clock()-self.times[name],3), ready_at=round(clock()-t0,3),
                           launch=sb["metadata"]["labels"].get(launch), original=uid(pod)==self.baseline["busy"]["pod"],
                           injected=injected(pod["spec"]), pod=uid(pod), dns=pod["spec"]["dnsPolicy"])
                emit("ready", ns=self.ns, name=name, **self.outcome[name])
        return stock

    def ask(self, name, t0):
        self.times[name] = clock()
        self.claims[name] = self.create("SandboxClaim", name, dict(warmPoolRef=dict(name="busy")))
        emit("request", ns=self.ns, name=name, at=round(self.times[name]-t0,3))

    def complete(self):
        stock, _, _ = self.view()
        states = self.listing(EXT, "sandboxwarmpools")
        return (len(states)==2 and all(p.get("status",{}).get("readyReplicas")==1 for p in states)
                and all(stock.values()) and stock)

    def finish(self, final, pre_restart):
        assert final == pre_restart
        assert len(self.outcome)==4
        assert len(set(m["pod"] for m in self.outcome.values()))==4
        assert all(m["dns"]=="ClusterFirst" for m in self.outcome.values())
        assert final["busy"]["injected"] == (self.scenario != "absent")
        assert all(not injected(t["spec"]["podTemplate"]["spec"]) and t["metadata"]["generation"]==1
                   for t in self.listing(EXT,"sandboxtemplates"))
        members=self.listing(CORE,"sandboxes")
        live={uid(p):p for p in self.listing(PODS,"pods") if ready(p)}
        assert len(live)==len(members)==6
        assert len(self.listing(EXT,"sandboxclaims"))==4
        for result in self.outcome.values():
            pod=live[result["pod"]]
            kube("-n",self.ns,"exec",pod["metadata"]["name"],"-c","runtime","--","test","-e","/tmp/available")
        emit("result", ns=self.ns, initial=self.baseline, steady=final,
             idle_changed=final["idle"]["pod"]!=self.baseline["idle"]["pod"],
             claims=self.outcome, stable_restart=True, successful_execs=4)

    def clean(self):
        kube("-n",self.ns,"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
        wait(lambda: all(not self.listing(k,g) for k,g in [
             (EXT,"sandboxclaims"),(EXT,"sandboxwarmpools"),(CORE,"sandboxes"),(PODS,"pods")]),"cleanup")
        kube("-n",self.ns,"delete","sandboxtemplates","--all","--timeout=45s")
        kube("delete","namespace",self.ns,"--wait=false")


def trial(build):
    groups=[Group(mode,build) for mode in variants]
    with ThreadPoolExecutor(3) as workers:
        def each(f):
            return list(workers.map(f,groups))
        run("previous")
        each(lambda g:g.provision())
        for g in groups:
            g.baseline = wait(g.complete, g.ns)
            assert all(x["injected"]==(g.scenario=="always") for x in g.baseline.values())
            emit("baseline",ns=g.ns, stock=g.baseline)
        stop()
        next(g for g in groups if g.scenario=="later").activate()
        if build=="pr":
            kube("apply","--server-side","--force-conflicts","-f","k8s/crds/")
        t0=clock()
        run(build)
        schedule=[(1.5,"one"), (4,"two"), (6.5,"three"), (16,"recovered")]
        while clock()-t0<90:
            assert manager.poll() is None
            if schedule and clock()-t0>=schedule[0][0]:
                _, key=schedule.pop(0)
                each(lambda g:g.ask(key,t0))
            stock=each(lambda g:g.observe(t0,"traffic"))
            if (clock()-t0>24 and all(all(x.values()) for x in stock)
                    and all(len(g.outcome)==4 for g in groups)):
                break
            time.sleep(.14)
        else:
            raise AssertionError("waiting for refill")
        before=each(lambda g:wait(g.complete, g.ns))
        stop()
        run(build)
        until=clock()+9
        while clock()<until:
            assert each(lambda g:g.observe(t0,"restart"))==before
            time.sleep(.25)
        for g,expected in zip(groups,before):
            g.finish(wait(g.complete,g.ns),expected)
        each(lambda g:g.clean())
        for g in groups:
            wait(lambda: not kube("get","namespace",g.ns,"--ignore-not-found","-o","name"),"namespace cleanup")
        emit("clean", build=build, groups=len(groups), claims=12)
        stop()


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"]=="true" and kube("config","current-context")=="kind-kind"
    from toleration import admission
    try:
        with admission():
            trial("previous")
            trial("pr")
    finally:
        stop()
