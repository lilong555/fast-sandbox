"""Compare adoption and rotation with an admission-injected toleration."""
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
    print("ADMISSION", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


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


def trial(build):
    ns="admission-"+build
    kube("create","namespace",ns)
    kube("label","namespace",ns,"test.example.org/inject=true")
    def listing(group,kind):
        return api(group+ns+"/"+kind)["items"]
    def make(kind,name,spec):
        return uid(api(EXT+ns+"/"+kind.lower()+"s",dict(apiVersion="extensions.agents.x-k8s.io/v1beta1",
              kind=kind,metadata=dict(name=name,namespace=ns),spec=spec)))
    def injected(pod_spec):
        return any(t.get("key")=="admission.example.org/pool" for t in pod_spec.get("tolerations",[]))
    def probe():
        sample=dict(apiVersion="agents.x-k8s.io/v1beta1",kind="Sandbox",metadata=dict(name="preview",namespace=ns),
                    spec=dict(podTemplate=dict(spec=dict(containers=[dict(name="app",image="busybox:1.37.0")]))))
        result=subprocess.run(["kubectl","create","--dry-run=server","-o","json","-f","-"],
            input=json.dumps(sample),capture_output=True,text=True,timeout=25)
        if result.returncode:raise RuntimeError(result.stderr[:700])
        admitted=json.loads(result.stdout)
        return injected(admitted["spec"]["podTemplate"]["spec"])
    wait(probe,"mutation on server-side preview",limit=25)
    pool_ids={}
    def snapshot():
        objects=listing(CORE,"sandboxes")
        pods={owner(p):p for p in listing(PODS,"pods") if ready(p)}
        pools={uid(p):p for p in listing(EXT,"sandboxwarmpools")}
        out={}
        for name,pid in pool_ids.items():
            member=[s for s in objects if owner(s)==pid]
            if len(member)!=1 or not ready(member[0]) or uid(member[0]) not in pods:
                return None
            sb=member[0]
            pod=pods[uid(sb)]
            st=pools[pid].get("status",{})
            if st.get("readyReplicas")!=1 or st.get("observedGeneration")!=pools[pid]["metadata"]["generation"]:
                return None
            assert injected(sb["spec"]["podTemplate"]["spec"]) and injected(pod["spec"])
            out[name]=dict(sandbox=uid(sb),pod=uid(pod),dns=pod["spec"]["dnsPolicy"],
                           updated_ready=st.get("updatedReadyReplicas"),hash=sb["metadata"]["labels"][LABEL])
        return out
    def record(stage):
        out=wait(snapshot,stage)
        emit(stage,build=build,pools=out)
        return out
    def patch(name,obj):
        api(EXT+ns+"/sandboxtemplates/"+name,dict(spec=obj),method="PATCH")
    try:
        run("previous")
        for name in ["strict","allow","pinned","enable","disable","change","metadata"]:
            app=dict(name="runtime",image="busybox:1.37.0",imagePullPolicy="IfNotPresent",command=["sh","-c","exec sleep 1200"])
            pod=dict(automountServiceAccountToken=False,containers=[app],terminationGracePeriodSeconds=1)
            if name=="pinned":
                pod["dnsPolicy"]="ClusterFirst"
            spec=dict(podTemplate=dict(spec=pod))
            if name not in ["strict","enable"]:
                spec["networkPolicy"]=dict(egress=[{}])
            make("SandboxTemplate",name,spec)
            pool_ids[name]=make("SandboxWarmPool",name,dict(replicas=1,sandboxTemplateRef=dict(name=name),updateStrategy=dict(type="Recreate")))
        old=record("old")
        stop()
        for name,spec in [("enable",dict(networkPolicy=dict(egress=[{}]))),("disable",dict(networkPolicy=None)),
                           ("metadata",dict(podTemplate=dict(metadata=dict(labels={"revision":"b"}))))]:
            patch(name,spec)
        # Change a user-supplied container setting independently of the network policy.
        updated=api(EXT+ns+"/sandboxtemplates/change")["spec"]["podTemplate"]["spec"]
        updated["containers"][0]["env"]=[dict(name="RELEASE",value="two")]
        patch("change",dict(podTemplate=dict(spec=updated)))
        t0=time.monotonic()
        run(build)
        prior=None
        while time.monotonic()-t0<16:
            sandboxOwners={uid(s):owner(s) for s in listing(CORE,"sandboxes") if ready(s)}
            livePods={owner(p):uid(p) for p in listing(PODS,"pods") if ready(p)}
            active={name:sorted(livePods[id] for id,pool in sandboxOwners.items() if pool==pid and id in livePods) for name,pid in pool_ids.items()}
            elapsed=round(time.monotonic()-t0,3)
            if active!=prior:
                emit("capacity",build=build,seconds=elapsed,ready=active)
                prior=active
            time.sleep(0.2)
        after=record("upgrade")
        stop()
        run(build)
        time.sleep(10)
        later=record("restart")
        assert all(after[n]["pod"]==later[n]["pod"] for n in old)
        claims={n:make("SandboxClaim",n,dict(warmPoolRef=dict(name=n))) for n in pool_ids}
        def claimed():
            all_items=listing(EXT,"sandboxclaims")
            return len(all_items)==len(claims) and all(ready(c) for c in all_items)
        wait(claimed,"claims after upgrade")
        refill=record("refill")
        pods={owner(p):p for p in listing(PODS,"pods") if ready(p)}
        members={owner(s):s for s in listing(CORE,"sandboxes")}
        for n,cid in claims.items():
            sb=members[cid]
            pod=pods[uid(sb)]
            assert injected(pod["spec"])
            version=kube("-n",ns,"exec",pod["metadata"]["name"],"-c","runtime","--","sh","-c",'printf "%s" "${RELEASE:-one}"')
            current=uid(pod)==later[n]["pod"]
            emit("claim",name=n,build=build,old=old[n]["pod"]==uid(pod),from_stock=current,dns=pod["spec"]["dnsPolicy"],
                 release=version,refill=refill[n]["dns"],labels=pod["metadata"].get("labels",{}).get("revision"))
            if build=="pr":
                assert current
                assert pod["spec"]["dnsPolicy"]==("None" if n in ("strict","disable") else "ClusterFirst")
                assert version==("two" if n=="change" else "one")
        kube("-n",ns,"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
        wait(lambda: all(not listing(k,g) for k,g in [
             (EXT,"sandboxclaims"),(EXT,"sandboxwarmpools"),(CORE,"sandboxes"),(PODS,"pods")]),"cleanup")
        kube("-n",ns,"delete","sandboxtemplates","--all","--timeout=45s")
        kube("delete","namespace",ns,"--timeout=75s")
        emit("clean",build=build)
    except Exception:
        for version in ("previous",build):
            path=ROOT/(version+".log")
            if path.exists():print(path.read_text(errors="replace")[-1000:])
        raise
    finally:
        stop()


if __name__=="__main__":
    assert os.environ["GITHUB_ACTIONS"]=="true" and kube("config","current-context")=="kind-kind"
    from toleration import admission
    with admission():
        for variant in ["pr"]:
            trial(variant)
