"""Measure natural stock and claim recovery after raising object count quotas."""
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
    print("QUOTA", json.dumps(dict(stage=stage, **values), sort_keys=True), flush=True)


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


RESOURCE="count/sandboxes.agents.x-k8s.io"
WINDOWS=(35,175,350,480)
kind=os.environ["MODE"]
MODELS=("quiet","claim","template")
names={f"quota-{seconds}-{mode}":(seconds,mode) for seconds in WINDOWS for mode in MODELS}
ids={}
released={}
raised={}
claims={}
completed={}
ready_at={}
handed={}
t0=None

def tick():
    return round(clock()-t0,3)

def mk(ns,kind,spec):
    return uid(api(EXT+ns+"/"+kind.lower()+"s", dict(apiVersion="extensions.agents.x-k8s.io/v1beta1",
        kind=kind,metadata=dict(name="agent",namespace=ns),spec=spec)))

def snapshot(r,kind):
    return [x for x in api(r.removesuffix("namespaces/")+kind)["items"] if x["metadata"]["namespace"] in names]

def setup():
    for name in names:
        kube("create","ns",name)
        api(PODS+name+"/resourcequotas",dict(apiVersion="v1",kind="ResourceQuota",metadata=dict(name="cap",namespace=name),spec=dict(hard={RESOURCE:"0"})))
        cmd=dict(name="worker",image="busybox:1.37.0",imagePullPolicy="IfNotPresent",command=["sh","-c","exec sleep 2500"])
        mk(name,"SandboxTemplate",dict(podTemplate=dict(spec=dict(automountServiceAccountToken=False,containers=[cmd],terminationGracePeriodSeconds=1)),networkPolicy=dict(egress=[{}])))
    for name in names:
        wait(lambda:api(PODS+name+"/resourcequotas/cap").get("status",{}).get("used",{}).get(RESOURCE)=="0",name+" quota")
        ids[name]=mk(name,"SandboxWarmPool",dict(replicas=1,sandboxTemplateRef=dict(name="agent"),updateStrategy=dict(type="OnReplenish")))

def open_quota(name):
    api(PODS+name+"/resourcequotas/cap",dict(spec=dict(hard={RESOURCE:"8"})),"PATCH")
    raised[name]=tick()
    emit("raised",ns=name,at=raised[name])

def start():
    global manager
    with (ROOT/"quota.log").open("w") as log:
        manager=subprocess.Popen([str(ROOT/"pool"),"--extensions=true","--leader-elect=false"],stdout=log,stderr=subprocess.STDOUT)
    emit("started",at=tick(),groups=len(names),mode=kind)

def observe():
    for q in snapshot(PODS,"resourcequotas"):
        ns=q["metadata"]["namespace"]
        if ns in raised and ns not in released and q.get("status",{}).get("hard",{}).get(RESOURCE)=="8":
            released[ns]=tick()
            emit("verified-quota",ns=ns,at=released[ns],used=q["status"]["used"][RESOURCE])
    all_pools={uid(p):p for p in snapshot(EXT,"sandboxwarmpools")}
    members=snapshot(CORE,"sandboxes")
    live={owner(p):p for p in snapshot(PODS,"pods") if ready(p)}
    states={uid(c):c for c in snapshot(EXT,"sandboxclaims")}
    for name,(s,mode) in names.items():
        p=all_pools[ids[name]]
        st=p.get("status",{})
        owned=[x for x in members if owner(x)==ids[name]]
        assert len(owned)<=1 and p["metadata"]["generation"]==1
        if name not in raised:
            assert not owned
            continue
        if owned and name not in completed:
            completed[name]=tick()
            emit("created",ns=name,at=tick(),sandbox=uid(owned[0]))
        if owned and ready(owned[0]) and uid(owned[0]) in live and st.get("readyReplicas")==1 and name not in ready_at:
            ready_at[name]=tick()
            emit("stock-ready",ns=name,at=ready_at[name],sandbox=uid(owned[0]),pod=uid(live[uid(owned[0])]))
        if name in released and tick()-released[name]>=2 and name not in claims and mode!="quiet":
            if mode=="claim":
                claims[name]=mk(name,"SandboxClaim",dict(warmPoolRef=dict(name="agent")))
            else:
                api(EXT+name+"/sandboxtemplates/agent",dict(metadata=dict(annotations={"check.example.org/reference":"one"})),"PATCH")
                claims[name]=None
            emit("action",ns=name,at=tick(),kind=mode)
        cid=claims.get(name)
        if cid and name not in handed and cid in states and ready(states[cid]):
            sb=next((m for m in members if owner(m)==cid and ready(m) and uid(m) in live),None)
            if not sb:continue
            handed[name]=tick()
            emit("bound",ns=name,at=handed[name],sandbox=uid(sb),pod=uid(live[uid(sb)]),launch=sb["metadata"]["labels"].get("agents.x-k8s.io/launch-type"))

def test():
    global t0
    setup()
    t0=clock()
    start()
    pending={name for name in names}
    logat=30
    while tick()<1080:
        assert manager.poll() is None
        for name in sorted(tuple(pending)):
            if tick()>=names[name][0]:
                open_quota(name)
                pending.remove(name)
        observe()
        if tick()>logat:
            emit("summary",at=tick(),released=len(released),bound=len(handed),ready=len(ready_at))
            logat+=30
        if len(ready_at)==len(names) and len(handed)==len(WINDOWS):break
        time.sleep(.45 if any(abs(tick()-x)<10 for x in WINDOWS) else 1.2)
    assert len(released)==len(names)
    emit("final",at=tick(),ready=sorted(ready_at),pending=sorted(set(names)-set(ready_at)))
    sb=snapshot(CORE,"sandboxes")
    active={owner(s):s for s in sb if ready(s)}
    ready_pods={owner(p):p for p in snapshot(PODS,"pods") if ready(p)}
    for name,cid in claims.items():
        if cid:
            assert cid in active
            p=ready_pods[uid(active[cid])]
            assert kube("-n",name,"exec",p["metadata"]["name"],"-c","worker","--","sh","-c","printf ok")=="ok"
            emit("exec",ns=name,ok=True)
    for name in names:
        kube("-n",name,"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
    wait(lambda: not any(snapshot(r,kind) for r,kind in [(CORE,"sandboxes"),(PODS,"pods"),(EXT,"sandboxwarmpools"),(EXT,"sandboxclaims")]),"removal",100)
    kube("delete","ns",*names,"--timeout=130s")
    emit("clean",namespaces=len(names),claims=len(handed),at=tick())
    assert len(ready_at)==len(names) and len(handed)==len(WINDOWS)

if __name__=="__main__":
    assert os.environ["GITHUB_REPOSITORY"]=="lilong555/fast-sandbox" and kube("config","current-context")=="kind-kind"
    try:test()
    finally:
        stop()
        p=ROOT/"quota.log"
        if p.is_file():
            lines=p.read_text(errors="replace").splitlines()
            for name in names:
                denied=[x for x in lines if name in x and "Failed to create pool sandbox" in x and "exceeded quota" in x]
                stamps=sorted({x.split()[0] for x in denied if x.startswith("20") and x[4]=="-" and len(x.split()[0])<35})
                emit("rejections",ns=name,lines=len(denied),timestamps=stamps)
