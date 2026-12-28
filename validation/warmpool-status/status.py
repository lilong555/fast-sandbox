"""Exercise KEP-1327's conditional counter cleanup against real extension writers."""
from pathlib import Path
import http.client
import json
import os
import subprocess
import time

ns = "status-rollback"
core = "/apis/agents.x-k8s.io/v1beta1/namespaces/" + ns + "/"
ext = "/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/" + ns + "/"
k8s = "/api/v1/namespaces/" + ns + "/"
pools = ext + "sandboxwarmpools/"
template = ext + "sandboxtemplates/template"
root = Path(os.environ["RUNNER_TEMP"])
started = time.monotonic()
manager = None
names = {}
keys = ("updatedReplicas", "updatedReadyReplicas")


def write(stage, **kwargs):
    print("COUNTERS", json.dumps(dict(stage=stage, seconds=round(time.monotonic()-started, 3), **kwargs), sort_keys=True), flush=True)


def kube(*args):
    return subprocess.check_output(["kubectl", *args], text=True, timeout=100).strip()


def api(path, payload=None, method="GET", conflict=False):
    deadline=time.monotonic()+30
    while True:
        try:
            return request(path,payload,method,conflict)
        except RuntimeError as err:
            if (method!="GET" or err.args!=((method,path,429,"storage is (re)initializing"),)
                    or time.monotonic()>=deadline):
                raise
            write("storage-initializing",path=path)
            time.sleep(.4)


def request(path,payload,method,conflict):
    conn = http.client.HTTPConnection("127.0.0.1", 18009, timeout=20)
    mime = "application/merge-patch+json" if method == "PATCH" else "application/json"
    try:
        conn.request(method, path, json.dumps(payload) if payload is not None else None, {"Content-Type": mime})
        response = conn.getresponse()
        result = json.loads(response.read())
        if conflict:
            assert response.status == 409 and result["reason"] == "Conflict", (response.status, result.get("message"))
        elif not 200 <= response.status < 300:
            raise RuntimeError((method, path, response.status, result.get("message", "")[:240]))
        return result
    finally:
        conn.close()


def wait(fn, purpose):
    end = time.monotonic()+100
    while time.monotonic()<end:
        if manager and manager.poll() is not None:
            raise RuntimeError("controller stopped")
        x = fn()
        if x:
            return x
        time.sleep(.2)
    for wp in api(ext+"sandboxwarmpools")["items"]:
        print(wp["metadata"]["name"], wp["metadata"]["generation"], wp.get("status"))
    raise RuntimeError("timeout at "+purpose)


def stop():
    global manager
    if manager:
        manager.terminate()
        manager.wait(40)
    manager = None


def run(binary):
    global manager
    assert manager is None
    with (root/(binary+".log")).open("a") as f:
        manager = subprocess.Popen([str(root/binary), "--extensions=true", "--leader-elect=false"], stdout=f, stderr=subprocess.STDOUT)
    write("controller", binary=binary)


def uid(obj):
    return obj["metadata"]["uid"]


def owner(obj):
    return next((r["uid"] for r in obj["metadata"].get("ownerReferences",[]) if r.get("controller")), None)


def ready(obj):
    return not obj["metadata"].get("deletionTimestamp") and any(
        c["type"]=="Ready" and c["status"]=="True" for c in obj.get("status",{}).get("conditions",[]))


def create(kind,name,**spec):
    return uid(api(ext+kind.lower()+"s",dict(apiVersion="extensions.agents.x-k8s.io/v1beta1",
        metadata=dict(namespace=ns,name=name),kind=kind,spec=spec),method="POST"))


def pod_template(version):
    return dict(spec=dict(terminationGracePeriodSeconds=1,automountServiceAccountToken=False,dnsPolicy="ClusterFirst",
       containers=[dict(name="runtime",image="busybox:1.37.0",imagePullPolicy="IfNotPresent",
                        env=[dict(name="BUILD",value=version)],command=["sh","-c","exec sleep 1200"])]))


def create_pool(name,kind,count):
    names[name] = create("SandboxWarmPool",name,replicas=count,sandboxTemplateRef=dict(name="template"),updateStrategy=dict(type=kind))


def sample(check=None):
    ss=api(core+"sandboxes")["items"]
    wp={v["metadata"]["name"]:v for v in api(ext+"sandboxwarmpools")["items"]}
    pods={owner(v):v for v in api(k8s+"pods")["items"] if ready(v)}
    res={}
    for name,wp_uid in names.items():
        obj=wp[name]
        assert wp_uid==uid(obj)
        st=obj.get("status",{})
        spec=obj["spec"]
        gen=obj["metadata"]["generation"]
        num=spec["replicas"]
        rows=[s for s in ss if owner(s)==wp_uid]
        if len(rows)!=num or st.get("readyReplicas",0)!=num or st.get("replicas",0)!=num or st.get("observedGeneration")!=gen:
            return None
        if not all(ready(s) and uid(s) in pods for s in rows):
            return None
        counts=[st.get(k) for k in keys]
        if check=="exact" and counts!=[num,num]:
            return None
        if check=="absent" and any(k in st for k in keys):
            return None
        builds=sorted(next(x["value"] for x in pods[uid(s)]["spec"]["containers"][0]["env"] if x["name"]=="BUILD") for s in rows)
        res[name]=dict(strategy=spec["updateStrategy"]["type"],replicas=num,ready=st.get("readyReplicas",0),
                       generation=gen,observed=st["observedGeneration"],updated=counts,builds=builds,
                       pod_ids=sorted(uid(pods[uid(s)]) for s in rows))
    return res


def record(stage,check=None):
    result=wait(lambda:sample(check),stage)
    write(stage,pools=result)
    return result


def cleanup(name,force_conflict=False):
    assert manager is None
    path=pools+name
    before=api(path)
    def patch(obj,stale):
        return api(path+"/status",dict(metadata={"resourceVersion":obj["metadata"]["resourceVersion"]},
                   status={k:None for k in keys}),method="PATCH",conflict=stale)
    if force_conflict:
        api(path,{"metadata":{"annotations":{"test.example.org/step":"hold"}}},method="PATCH")
        patch(before,True)
        latest=api(path)
        assert uid(latest)==uid(before) and latest["status"]==before["status"]
        before=latest
    patch(before,False)
    after=api(path)
    assert uid(after)==uid(before) and before["spec"]==after["spec"]
    assert before["metadata"]["generation"]==after["metadata"]["generation"]
    assert after["status"]=={k:v for k,v in before["status"].items() if k not in keys}
    assert before["metadata"].get("annotations")==after["metadata"].get("annotations")
    write("cleared",name=name,conflict_409=force_conflict,other_fields_preserved=True)


def scale(n):
    for name in names:
        api(pools+name,{"spec":{"replicas":n}},method="PATCH")


def wait_storage(version):
    kube("wait","--for=condition=Established","--timeout=45s","crd","--all")
    for path in (ext+"sandboxwarmpools",ext+"sandboxclaims",ext+"sandboxtemplates",core+"sandboxes"):
        api(path)
    write("storage-ready",schema=version)


def test():
    kube("create","namespace",ns)
    run("latest")
    create("SandboxTemplate","template",podTemplate=pod_template("one"))
    for suffix,strategy in [("lazy","OnReplenish"),("fresh","Recreate"),("roll","RollingUpdate")]:
        for group in ("retained","cleared"):
            create_pool(group+"-"+suffix,strategy,1)
    record("active","exact")
    scale(0)
    record("known-zero","exact")
    scale(1)
    record("before-rollback","exact")
    stop()
    for name in names:
        if name.startswith("cleared-"):
            cleanup(name,True)
    record("prepared")
    run("previous")
    scale(0)
    record("empty")
    api(template,{"spec":{"podTemplate":pod_template("two")}},method="PATCH")
    scale(2)
    create_pool("born-old","OnReplenish",1)
    full=record("active-old")
    assert all(r["builds"]==["two"]*r["replicas"] for r in full.values())
    ids={name:create("SandboxClaim",name,warmPoolRef=dict(name=name)) for name in names}
    def claimed():
        cl=api(ext+"sandboxclaims")["items"]
        return len(cl)==len(ids) and all(ready(c) for c in cl)
    wait(claimed,"all claims ready")
    record("refill")
    sbs={owner(s):s for s in api(core+"sandboxes")["items"]}
    pods={owner(p):p for p in api(k8s+"pods")["items"] if ready(p)}
    for name,cid in ids.items():
        pod=pods[uid(sbs[cid])]
        v=kube("-n",ns,"exec",pod["metadata"]["name"],"-c","runtime","--","printenv","BUILD")
        assert uid(pod) in full[name]["pod_ids"] and v=="two"
        write("claim",name=name,value=v,original=True)
    stop()
    run("previous")
    time.sleep(32)
    late=record("old-restarted")
    for name,r in late.items():
        if not name.startswith("retained-"):
            assert r["updated"]==[None,None]
    stop()
    run("latest")
    back=record("re-upgraded","exact")
    assert all(back[k]["pod_ids"]==late[k]["pod_ids"] for k in names)
    for name,r in back.items():
        if r["strategy"]=="RollingUpdate":
            api(pools+name,dict(spec=dict(updateStrategy=dict(type="OnReplenish",rollingUpdate=None))),method="PATCH")
    record("portable","exact")
    stop()
    for name in names:
        cleanup(name)
    record("all-cleared","absent")
    kube("apply","--server-side","--force-conflicts","-f",str(root/"previous-crds"))
    wait_storage("old")
    run("previous")
    scale(1)
    record("old-crd","absent")
    stop()
    kube("apply","--server-side","--force-conflicts","-f","k8s/crds/")
    wait_storage("new")
    run("latest")
    record("new-crd","exact")
    kube("-n",ns,"delete","sandboxwarmpools,sandboxclaims","--all","--wait=false")
    wait(lambda: all(not api(path)["items"] for path in [ext+"sandboxclaims",ext+"sandboxwarmpools",core+"sandboxes",k8s+"pods"]),"deletion")
    kube("-n",ns,"delete","sandboxtemplates","--all","--timeout=40s")
    kube("delete","namespace",ns,"--timeout=55s")
    write("clean",pools=len(names),claims=len(ids))


if __name__=="__main__":
    assert os.environ["GITHUB_ACTIONS"]=="true" and kube("config","current-context")=="kind-kind"
    try:
        test()
    except Exception:
        for log in ("previous.log","latest.log"):
            f=root/log
            if f.is_file():
                print(f.read_text(errors="replace")[-1100:])
        raise
    finally:
        stop()
