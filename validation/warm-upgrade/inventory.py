"""Check template revision counts against Pods during a controller upgrade."""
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
    print("INVENTORY", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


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


def trial(build):
    ns = "labels-" + build
    plans = {"replace-"+k: "Recreate" for k in ("a", "b", "c")}
    plans.update({"rolling-"+k: "RollingUpdate" for k in ("a", "b")})
    plans.update({"mixed-explicit": "OnReplenish", "mixed-default": "OnReplenish",
                  "default": "Recreate", "pinned": "Recreate", "new": "Recreate"})
    pools = {}
    origins = {}
    started = clock()
    kube("create", "namespace", ns)

    def make(kind, name, spec):
        return uid(api(EXT+ns+"/"+kind.lower()+"s", dict(
            apiVersion="extensions.agents.x-k8s.io/v1beta1", kind=kind,
            metadata=dict(name=name, namespace=ns), spec=spec)))

    def stock(name):
        app = dict(name="runtime", image="busybox:1.37.0", imagePullPolicy="IfNotPresent",
                   command=["sh", "-c", "exec sleep 1800"])
        spec = dict(containers=[app], terminationGracePeriodSeconds=1)
        if not name.endswith("default"):
            spec["automountServiceAccountToken"] = False
        if name == "pinned":
            spec["dnsPolicy"] = "ClusterFirst"
        make("SandboxTemplate", name, dict(podTemplate=dict(spec=spec)))
        kind = "OnReplenish" if name.startswith("rolling-") else plans[name]
        pools[name] = make("SandboxWarmPool", name, dict(replicas=1,
                           sandboxTemplateRef=dict(name=name), updateStrategy=dict(type=kind)))

    def patch(kind, name, spec):
        api(EXT+ns+"/"+kind+"/"+name, {"spec": spec}, method="PATCH")

    def listing(kind, group=EXT):
        return api(group+ns+"/"+kind)["items"]

    def ping(stage, want_inventory, show=False):
        wp = {m["metadata"]["name"]:m for m in listing("sandboxwarmpools")}
        sb = listing("sandboxes", CORE)
        pods = {owner(p):p for p in listing("pods", PODS) if ready(p)}
        result = {}
        for name,pid in pools.items():
            pool = wp[name]
            expect = pool["spec"]["replicas"]
            status = pool.get("status", {})
            sbs = [m for m in sb if owner(m)==pid]
            if (status.get("observedGeneration")!=pool["metadata"]["generation"]
                or status.get("readyReplicas")!=expect or len(sbs)!=expect
                or not all(ready(m) and uid(m) in pods for m in sbs)
                or (want_inventory and "updatedReadyReplicas" not in status)):
                return None
            policy = sorted(pods[uid(m)]["spec"].get("dnsPolicy", "") for m in sbs)
            labels = [m["metadata"]["labels"][LABEL] for m in sbs]
            if stage in ("old", "armed"):
                origins.setdefault(name, {uid(m):uid(pods[uid(m)]) for m in sbs})
            current = sum(origins[name].get(uid(m))==uid(pods[uid(m)]) for m in sbs)
            result[name] = dict(dns=policy, originals=current, same_label=len(set(labels))==1,
                updated=status.get("updatedReplicas"), updated_ready=status.get("updatedReadyReplicas"),
                expected=expect, strategy=pool["spec"]["updateStrategy"]["type"])
        if show:
            emit(stage, build=build, elapsed_s=round(clock()-started, 3), pools=result)
        return result

    def record(stage, inventory=True):
        return wait(lambda: ping(stage,inventory,True), build+" "+stage+" complete", limit=100)

    def all_claimed():
        claims=listing("sandboxclaims")
        return len(claims)==len(pools) and all(ready(c) for c in claims)

    try:
        run("previous")
        for name in plans:
            if name!="new":
                stock(name)
        wait(lambda: ping("old",False), "previous manager initialized")
        for name in ("mixed-explicit","mixed-default"):
            patch("sandboxtemplates",name,dict(networkPolicy={}))
        time.sleep(3)
        for name in ("mixed-explicit","mixed-default"):
            patch("sandboxwarmpools",name,dict(replicas=2))
        origins.clear()
        old=record("old", False)
        for name,x in old.items():
            expected=["ClusterFirst","None"] if name.startswith("mixed-") else ["ClusterFirst" if name=="pinned" else "None"]
            assert x["dns"]==expected and x["same_label"], (name,x)
        stop()
        kube("apply","--server-side","--force-conflicts","-f","k8s/crds/")
        run(build)
        for name in plans:
            if name.startswith("rolling-"):
                patch("sandboxwarmpools",name,dict(updateStrategy=dict(type="RollingUpdate",
                      rollingUpdate=dict(maxSurge=1,maxUnavailable=0))))
        stock("new")
        armed=record("armed")
        assert all(x["originals"]==x["expected"] for x in armed.values())
        for name in plans:
            if not name.startswith("mixed-"):
                patch("sandboxtemplates",name,dict(networkPolicy={}))
        changed=clock()
        time.sleep(12)
        record("policy")
        stop()
        run(build)
        time.sleep(12)
        stable=record("restarted")
        assert clock()-changed>23
        claims={name:make("SandboxClaim",name,dict(warmPoolRef=dict(name=name))) for name in plans}
        wait(all_claimed, "all claims ready")
        record("refill")
        sbs={owner(s):s for s in listing("sandboxes",CORE) if owner(s) in claims.values()}
        pods={owner(p):p for p in listing("pods",PODS) if ready(p)}
        for name,cid in claims.items():
            member=sbs[cid]
            pod=pods[uid(member)]
            resolv=kube("-n",ns,"exec",pod["metadata"]["name"],"-c","runtime","--","cat","/etc/resolv.conf")
            dns=pod["spec"]["dnsPolicy"]
            cluster="svc.cluster.local" in resolv
            emit("claim",build=build,pool=name,pod_dns=dns,cluster_search=cluster,original_pod=origins[name].get(uid(member))==uid(pod))
            assert (dns=="ClusterFirst")==cluster, (name,dns,cluster)
            if build=="version":
                assert stable[name]["updated_ready"]==1 and stable[name]["updated"]==1
                if not name.startswith("mixed-"):
                    assert dns=="ClusterFirst"
                    assert stable[name]["originals"]==int(name=="pinned")
                else:
                    assert stable[name]["originals"]==2
        kube("-n",ns,"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
        wait(lambda: all(not listing(k,g) for k,g in [
             ("sandboxclaims",EXT),("sandboxwarmpools",EXT),("sandboxes",CORE),("pods",PODS)]),"after deletion")
        kube("-n",ns,"delete","sandboxtemplates","--all","--timeout=40s")
        kube("delete","ns",ns,"--timeout=50s")
        emit("clean",build=build)
    except Exception:
        print((ROOT/(build+".log")).read_text(errors="replace")[-1100:] if (ROOT/(build+".log")).exists() else "manager not running")
        raise
    finally:
        stop()


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS")=="true" and kube("config","current-context")=="kind-kind"
    for variant in ("pr", "uid", "version"):
        trial(variant)
