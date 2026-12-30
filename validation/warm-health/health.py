"""Separate API quota failures, scheduler holds, missing inputs and healthy pacing."""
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
    print("HEALTH", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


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


names = ("sandbox-limit", "pod-limit", "partial", "no-template", "full", "selector", "gated", "warming", "healthy")
quota = {"sandbox-limit": ("count/sandboxes.agents.x-k8s.io",0), "pod-limit": ("pods",0), "partial": ("pods",1)}
targets = {name: (2 if name=="partial" else 3 if name=="healthy" else 1) for name in names}
experiment=os.environ["MODE"]
slow=experiment=="default"
parents={}
notes={}
events=set()
claim_ids={}
t0=None


def start():
    global manager
    flags=["--extensions=true","--leader-elect=false"]
    if not slow:
        flags.append("--sandbox-warm-pool-max-refill-rate=0.125")
    with (ROOT/"controller.log").open("a") as out:
        manager=subprocess.Popen([str(ROOT/"pool"),*flags],stdout=out,stderr=subprocess.STDOUT)
    emit("controller", mode=experiment, flags=flags, at=stamp())


def stamp():
    return round(clock()-t0,3)


def ns(name):
    return "health-"+name


def make(name, kind, spec):
    obj=dict(apiVersion="extensions.agents.x-k8s.io/v1beta1",kind=kind,
        metadata=dict(namespace=ns(name),name="agent"),spec=spec)
    return uid(api(EXT+ns(name)+"/"+kind.lower()+"s",obj))


def template(name):
    command="exec sleep 2400"
    app=dict(name="runtime",image="busybox:1.37.0",imagePullPolicy="IfNotPresent")
    if name=="warming":
        command="sleep 15; touch /tmp/ready; exec sleep 2400"
        app["readinessProbe"]={"exec":{"command":["test","-e","/tmp/ready"]},"periodSeconds":1}
    app.update(command=["sh","-c",command])
    pod=dict(automountServiceAccountToken=False,containers=[app],terminationGracePeriodSeconds=1)
    if name=="selector":pod["nodeSelector"]={"test.example.org/capacity":"active"}
    if name=="gated":pod["schedulingGates"]=[dict(name="test.example.org/reservation")]
    make(name, "SandboxTemplate", dict(podTemplate=dict(spec=pod),networkPolicy=dict(egress=[{}])))


def prepare():
    for name in names:
        kube("create","ns",ns(name))
        if name in quota:
            kind,limit=quota[name]
            api(PODS+ns(name)+"/resourcequotas",dict(apiVersion="v1",kind="ResourceQuota",metadata=dict(name="cap",namespace=ns(name)),spec=dict(hard={kind:str(limit)})))
        if name!="no-template":template(name)
    for name,(kind,limit) in quota.items():
        path=PODS+ns(name)+"/resourcequotas/cap"
        wait(lambda:api(path).get("status",{}).get("used",{}).get(kind)=="0",name+" quota",150)
        assert api(path)["status"]["hard"][kind]==str(limit)
    for name in names:
        settings=dict(replicas=targets[name],sandboxTemplateRef=dict(name="agent"),updateStrategy=dict(type="OnReplenish"))
        if not slow:settings["readinessGracePeriodSeconds"]=30
        parents[name]=make(name,"SandboxWarmPool",settings)


def list_all(root,resource):
    return [v for v in api(root.removesuffix("namespaces/")+resource)["items"] if v["metadata"]["namespace"].startswith("health-")]


def report_events():
    for e in list_all(PODS,"events"):
        obj=e.get("involvedObject",{})
        if obj.get("kind") not in ("SandboxWarmPool","Sandbox","Pod"):continue
        reason=e.get("reason","")
        if reason not in ("SandboxTemplateError","WarmPoolProgressing","WarmPoolNotProgressing","FailedScheduling","SandboxPodCreateFailed") and "exceeded quota" not in e.get("message",""):
            continue
        summary=(e["metadata"]["namespace"],obj.get("kind"),e.get("type"),reason,e.get("action"),"exceeded quota" in e.get("message",""))
        if summary in events:continue
        events.add(summary)
        emit("event", at=stamp(), values=summary)


def conditions(obj):
    return {c["type"]:[c["status"],c.get("reason"),c.get("observedGeneration")==obj["metadata"]["generation"],
                       "exceeded quota" in c.get("message","")] for c in obj.get("status",{}).get("conditions",[]) if c["type"] in ("PodScheduled","Ready")}


def observe(label=None):
    if manager.poll() is not None:raise AssertionError("manager stopped")
    pools={uid(k):k for k in list_all(EXT,"sandboxwarmpools")}
    sandboxes=list_all(CORE,"sandboxes")
    pods={owner(p):p for p in list_all(PODS,"pods")}
    result={}
    for name,pid in parents.items():
        pool=pools[pid]
        st=pool.get("status",{})
        owned=[s for s in sandboxes if owner(s)==pid]
        members={}
        for s in owned:
            pod=pods.get(uid(s))
            members[uid(s)]=dict(terminating=bool(s["metadata"].get("deletionTimestamp")),conditions=conditions(s),ready=ready(s),
               pod=uid(pod) if pod else None,pod_ready=bool(pod and ready(pod)))
        result[name]=dict(spec=pool["spec"]["replicas"],generation=pool["metadata"]["generation"],observed=st.get("observedGeneration"),
                   replicas=st.get("replicas"),ready=st.get("readyReplicas"),updated=st.get("updatedReplicas"),updated_ready=st.get("updatedReadyReplicas"),
                   members=members)
        if result[name]!=notes.get(name):
            emit("sample", at=stamp(), group=name, state=result[name])
            notes[name]=result[name]
    if label:
        report_events()
        emit("checkpoint", label=label, at=stamp(), state=result)
    return result


def full(x):
    return (x["spec"]==len(x["members"])==x["replicas"]==x["ready"] and x["observed"]==x["generation"] and
            all(m["pod_ready"] and m["ready"] and not m["terminating"] for m in x["members"].values()))


def recover():
    for name,(kind,_) in quota.items():
        api(PODS+ns(name)+"/resourcequotas/cap",dict(spec=dict(hard={kind:"8"})),"PATCH")
        emit("released", group=name, at=stamp())
    kube("label","node","kind-control-plane","test.example.org/capacity=active")
    for name in ("full","no-template"):template(name)
    api(EXT+ns("gated")+"/sandboxtemplates/agent",dict(spec=dict(podTemplate=dict(spec=dict(schedulingGates=None)))),"PATCH")
    for pod in api(PODS+ns("gated")+"/pods")["items"]:
        if pod["spec"].get("schedulingGates"):
            api(PODS+ns("gated")+"/pods/"+pod["metadata"]["name"],dict(spec=dict(schedulingGates=[])),"PATCH")
    emit("unblocked",at=stamp())


def test():
    global t0
    prepare()
    t0=clock()
    start()
    wait(lambda:full(observe()["full"]),"baseline",100)
    kube("-n",ns("full"),"delete","sandboxtemplate","agent","--timeout=30s")
    deleted=stamp()
    emit("source-removed", at=deleted)
    previous=0
    finish=max(deleted+52,465 if slow else 60)
    while stamp()<finish:
        observe()
        if int(stamp()//10)>previous:
            previous=int(stamp()//10)
            report_events()
        time.sleep(.5 if stamp()<68 else 1.4)
    before=observe("blocked")
    assert full(before["full"]) and all(full(before[n]) for n in ("healthy","warming"))
    assert not any(full(before[n]) for n in ("sandbox-limit","pod-limit","partial","selector","gated","no-template"))
    assert before["partial"]["ready"]==1
    original={n:set(x["members"]) for n,x in before.items()}
    api(EXT+ns("full")+"/sandboxwarmpools/agent",dict(spec=dict(replicas=2)),"PATCH")
    after_scale=clock()
    while clock()-after_scale<10:
        observe()
        time.sleep(.5)
    deficit=observe("scale-without-template")
    assert deficit["full"]["ready"]==1 and deficit["full"]["spec"]==2
    recover()
    released=clock()
    for mode,budget in (("natural",100),("restart",90)):
        if mode=="restart":
            stop()
            start()
        limit=clock()+budget
        while clock()<limit:
            s=observe()
            if all(full(x) for x in s.values()):break
            time.sleep(.4)
        pending=[name for name,x in observe(mode).items() if not full(x)]
        emit("recovery", at=stamp(), kind=mode, elapsed=round(clock()-released,3), pending=pending)
        if not pending:break
    assert not pending
    fresh=observe("recovered")
    stop()
    start()
    time.sleep(6)
    steady=observe("restarted")
    assert all(full(x) for x in steady.values())
    held={n:{i:m["pod"] for i,m in x["members"].items()} for n,x in steady.items()}
    assert all(set(fresh[n]["members"])==set(held[n]) for n in held)
    for name in names:claim_ids[name]=make(name,"SandboxClaim",dict(warmPoolRef=dict(name="agent")))
    def ready_claims():
        ok={uid(c) for c in list_all(EXT,"sandboxclaims") if ready(c)}
        return set(claim_ids.values())<=ok
    wait(ready_claims,"handoff",120)
    wait(lambda:all(full(x) for x in observe().values()),"refill",130)
    members={owner(s):s for s in list_all(CORE,"sandboxes") if owner(s) in claim_ids.values()}
    live={owner(p):p for p in list_all(PODS,"pods") if ready(p)}
    for name,cid in claim_ids.items():
        sb=members[cid]
        pod=live[uid(sb)]
        assert held[name].get(uid(sb))==uid(pod)
        value=kube("-n",ns(name),"exec",pod["metadata"]["name"],"-c","runtime","--","sh","-c","printf ready")
        assert value=="ready"
        emit("claim",group=name,sandbox=uid(sb),from_before_release=uid(sb) in original[name],
             pod=uid(pod),ready=True,exec_ok=True,at=stamp())
    observe("filled")
    for name in names:
        kube("-n",ns(name),"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
    wait(lambda:not any(list_all(r,k) for r,k in [(EXT,"sandboxclaims"),(EXT,"sandboxwarmpools"),(CORE,"sandboxes"),(PODS,"pods")]),"resource cleanup",120)
    kube("delete","namespace",*[ns(n) for n in names],"--timeout=120s")
    kube("label","node","kind-control-plane","test.example.org/capacity-")
    assert not [n for n in api("/api/v1/namespaces")["items"] if n["metadata"]["name"].startswith("health-")]
    emit("clean", at=stamp(), namespaces=len(names), claims=len(claim_ids))


if __name__=="__main__":
    assert os.environ["GITHUB_REPOSITORY"]=="lilong555/fast-sandbox" and experiment in ("default","paced")
    assert kube("config","current-context")=="kind-kind"
    try:
        test()
    finally:
        stop()
        log=(ROOT/"controller.log")
        if log.exists():
            data=log.read_text(errors="replace").splitlines()
            for name in quota:
                q=[x for x in data if ns(name) in x and "exceeded quota" in x]
                emit("logs",group=name, lines=len(q),create_rejected=bool(q))
