"""Check template revision counts against Pods during a controller upgrade."""
from concurrent.futures import ThreadPoolExecutor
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
    print("SERVICE "+json.dumps(dict(stage=stage, **values), sort_keys=True)+"\n", end="", flush=True)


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


def trial(build,server):
    ns = "labels-" + build
    plans = {"replace-"+k: "Recreate" for k in ("a", "b", "c")}
    if build!="previous":
        plans.update({"rolling-"+k: "RollingUpdate" for k in ("a", "b")})
    plans.update({"mixed-explicit": "OnReplenish", "mixed-default": "OnReplenish",
                  "default": "Recreate", "pinned": "Recreate", "new": "Recreate", "unmanaged":"Recreate"})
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
            result[name] = dict(dns=policy, hashes=sorted(labels), originals=current, same_label=len(set(labels))==1,
                updated=status.get("updatedReplicas"), updated_ready=status.get("updatedReadyReplicas"),
                expected=expect, strategy=pool["spec"]["updateStrategy"]["type"])
        if show:
            emit(stage, build=build, elapsed_s=round(clock()-started, 3), pools=result)
        return result

    def record(stage, inventory=True):
        return wait(lambda: ping(stage,inventory and build!="previous",True), build+" "+stage+" complete", limit=100)


    try:
        run("previous")
        for name in plans:
            if name!="new":
                stock(name)
        wait(lambda: ping("old",False), "previous manager initialized")
        for name in ("mixed-explicit","mixed-default"):
            patch("sandboxtemplates",name,dict(networkPolicy=dict(egress=[{}])))
        time.sleep(3)
        for name in ("mixed-explicit","mixed-default"):
            patch("sandboxwarmpools",name,dict(replicas=2))
        origins.clear()
        old=record("old", False)
        for name,x in old.items():
            expected=["ClusterFirst","None"] if name.startswith("mixed-") else ["ClusterFirst" if name=="pinned" else "None"]
            assert x["dns"]==expected and x["same_label"], (name,x)
        stop()
        if build!="previous":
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
            if name=="unmanaged":
                patch("sandboxtemplates",name,dict(networkPolicyManagement="Unmanaged"))
            elif not name.startswith("mixed-"):
                patch("sandboxtemplates",name,dict(networkPolicy=dict(egress=[{}])))
        changed=clock()
        time.sleep(12)
        record("policy")
        stop()
        run(build)
        time.sleep(12)
        stable=record("restarted")
        assert clock()-changed>23
        taken={}
        def allocate(batch, names):
            claim_ids={name:make("SandboxClaim",batch+"-"+name,dict(warmPoolRef=dict(name=name))) for name in names}
            def complete():
                statuses={uid(c):ready(c) for c in listing("sandboxclaims")}
                return all(statuses.get(cid) for cid in claim_ids.values())
            wait(complete, "Claim readiness")
            record("refill-"+batch)
            sbs={owner(s):s for s in listing("sandboxes", CORE) if owner(s) in claim_ids.values()}
            pods={owner(p):p for p in listing("pods",PODS) if ready(p)}
            for name,cid in claim_ids.items():
                sb=sbs[cid]
                pod=pods[uid(sb)]
                taken[batch,name]=dict(claim=cid,sandbox=uid(sb),pod=uid(pod),pod_name=pod["metadata"]["name"],
                      original=origins[name].get(uid(sb))==uid(pod),policy=pod["spec"]["dnsPolicy"])
            return clock()

        def check(batch,stage,st):
            sbs={owner(s):s for s in listing("sandboxes",CORE)}
            pods={owner(p):p for p in listing("pods",PODS) if ready(p)}
            readyclaims={uid(c) for c in listing("sandboxclaims") if ready(c)}
            def one(key):
                item=taken[key]
                sb=sbs[item["claim"]]
                assert item["claim"] in readyclaims and uid(sb)==item["sandbox"] and uid(pods[uid(sb)])==item["pod"]
                cmd=(
                    'if grep -q svc.cluster.local /etc/resolv.conf; then echo SEARCH; else echo EXTERNAL; fi; '
                    'for host in "$1" warm-sentinel.check-svc.svc.cluster.local; do '
                    'out="$(timeout 6 wget -q -T 4 -O - "http://$host:8080/probe" 2>/dev/null || true)"; '
                    'if [ "$out" = pool-response ]; then echo PASS; else echo NO_RESPONSE; fi; done'
                )
                since=round(clock()-st,3)
                text=kube("-n",ns,"exec",item["pod_name"],"-c","runtime","--","sh","-c",cmd,"sh",server)
                status,direct,byname=text.splitlines()
                assert direct=="PASS", (key,stage,text)
                assert (status=="SEARCH")== (item["policy"]=="ClusterFirst")
                emit("request", build=build,batch=batch,stage_name=stage,name=key[1],original=item["original"],
                     pod_uid=item["pod"],policy=item["policy"],search=status=="SEARCH",direct=direct=="PASS",
                     service=byname=="PASS",since_allocation=since)
                return key[1],byname=="PASS"
            with ThreadPoolExecutor(max_workers=5) as clients:
                return dict(clients.map(one,[key for key in taken if key[0]==batch]))

        st=allocate("first",list(plans))
        first=check("first","initial",st)
        assert first["pinned"],first
        stop()
        run(build)
        time.sleep(max(0,35-(clock()-st)))
        record("restarted-with-claims")
        late=check("first","second",st)
        spare=[name for name in plans if not name.startswith("mixed-")]
        second=allocate("refilled",spare)
        after=check("refilled","next-claim",second)
        assert all(after.values()),after
        if build=="preserve":
            assert all(first[name] and late[name] for name in spare), (first,late)
            assert all(x["updated_ready"]==1 and x["updated"]==1 for x in stable.values())
            assert all(stable[k]["originals"]==int(k=="pinned") for k in spare)
            stop()
            run("previous")
            time.sleep(12)
            rollback=record("rollback",False)
            assert all(rollback[n]["dns"]==["ClusterFirst"] for n in spare)
            check("refilled","rollback",second)
            stop()
            run(build)
            time.sleep(8)
            record("upgraded-again")
            check("refilled","upgraded-again",second)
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
    kube("create","namespace","check-svc")
    try:
        kube("-n","check-svc","run","warm-sentinel","--image=busybox:1.37.0","--image-pull-policy=IfNotPresent",
             "--port=8080","--restart=Never","--command","--","sh","-c","mkdir /tmp/www; echo pool-response >/tmp/www/probe; exec httpd -f -p 8080 -h /tmp/www")
        kube("-n","check-svc","wait","--for=condition=Ready","pod/warm-sentinel","--timeout=60s")
        kube("-n","check-svc","expose","pod","warm-sentinel","--port=8080","--target-port=8080")
        server=kube("-n","check-svc","get","service","warm-sentinel","-o","jsonpath={.spec.clusterIP}")
        for variant in ("pr","preserve"):
            trial(variant,server)
    finally:
        kube("delete","namespace","check-svc","--timeout=70s")
        emit("sentinel-clean")
