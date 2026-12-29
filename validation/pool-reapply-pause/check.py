"""Exercise repeated wildcard assignment, image snapshot, handback and recovery."""
import json
import os
import subprocess
import time
from pathlib import Path

phase = os.environ["SCENARIO"]
log = Path(os.environ["RUNNER_TEMP"]) / "manager.log"
pools = ["job-a", "job-b", "job-c", "control"]
edited = pools[:3]
t0 = time.monotonic()
process = None

def note(label, obj):
    print("REAPPLY",json.dumps(dict(elapsed=round(time.monotonic()-t0,3),scenario=phase,event=label,value=obj),sort_keys=True),flush=True)

def k(*args, body=None):
    result = subprocess.run(["kubectl", "-n", "default", *args], capture_output=True, text=True, timeout=45, input=json.dumps(body) if body else None)
    if result.returncode:
        raise RuntimeError([args, result.stderr])
    return result.stdout

def create(kind, name, spec):
    k("apply", "-f", "-", body={"apiVersion":"sandbox.opensandbox.io/v1alpha1", "kind":kind, "metadata":{"name":name}, "spec":spec})

def start():
    global process
    with log.open("a") as f:
        process = subprocess.Popen([os.environ["RUNNER_TEMP"] + "/manager","--health-probe-bind-address=127.0.0.1:18333","--snapshot-registry="+os.environ["REGISTRY"],"--snapshot-registry-insecure=true","--image-committer-image=local/committer:probe","--commit-job-timeout=100s"], stdout=f, stderr=subprocess.STDOUT)
    note("manager started", process.pid)

def stop():
    if process is not None and process.poll() is None:
        process.terminate()
        process.wait(timeout=25)
        note("manager stopped", process.returncode)

def patch(name, **spec):
    k("patch","batchsandboxes.sandbox.opensandbox.io",name,"--type=merge","-p",json.dumps({"spec":spec}))

def snapshot():
    if process.poll() is not None:
        raise RuntimeError("manager exited")
    info = {"all_pods":{}, "pod":{}, "sandbox":{}, "pool":{}, "snapshot":{}}
    for o in json.loads(k("get", "pools.sandbox.opensandbox.io,batchsandboxes.sandbox.opensandbox.io,pods,sandboxsnapshots.sandbox.opensandbox.io", "-o", "json"))["items"]:
        meta = o["metadata"]
        name = meta["name"]
        a = meta.get("annotations", {})
        st = o.get("status", {})
        spec = o.get("spec", {})
        reasons = {x["type"]:x.get("reason") for x in st.get("conditions",[]) if x.get("status")=="True"}
        if o["kind"]=="Pod" and meta.get("labels",{}).get("probe"):
            info["all_pods"][name] = meta["uid"]
            if "Ready" in reasons and not meta.get("deletionTimestamp"):
                info["pod"][name] = [meta["uid"],meta.get("ownerReferences",[{}])[0].get("name"),st.get("podIP")]
        elif o["kind"]=="BatchSandbox":
            alloc=json.loads(a.get("sandbox.opensandbox.io/alloc-status","{}"))
            info["sandbox"][name]=dict(phase=st.get("phase"),template=bool(spec.get("template")),pool=spec.get("poolRef"),gen=meta["generation"],ack=st.get("pauseObservedGeneration"),intent=spec.get("pause"),pods=alloc.get("pods") or [],src=alloc.get("poolRef"),err=reasons.get("PauseFailed"),endpoints=a.get("sandbox.opensandbox.io/endpoints"))
        elif o["kind"]=="SandboxSnapshot":
            info["snapshot"][spec["sandboxName"]]=dict(phase=st.get("phase"),reason=reasons.get("Failed"),pod=st.get("sourcePodName"))
        elif o["kind"]=="Pool":
            info["pool"][name]=[st.get("available",0),st.get("allocated",0)]
    return info

def wait(title, ok, timeout=95):
    deadline=time.monotonic()+timeout
    while True:
        s=snapshot()
        if ok(s):
            note(title,s)
            return s
        if time.monotonic()>deadline:
            note("timeout "+title,s)
            raise RuntimeError(title)
        time.sleep(0.65)

def check_marker(pod, name):
    assert k("exec",pod,"--","cat","/tmp/probe").strip()==name

def run():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and k("config","current-context").strip()=="kind-kind"
    assert phase in ("pair","integrated")
    start()
    template={"metadata":{"labels":{"probe":"src"}},"spec":{"automountServiceAccountToken":False,
        "terminationGracePeriodSeconds":1,"containers":[{"name":"main","image":"busybox:1.37.0",
        "imagePullPolicy":"IfNotPresent","command":["sh","-c","exec sleep 1800"]}]}}
    spec={"poolRef":"*","replicas":1,"template":template}
    create("Pool","src",{"capacitySpec":{"bufferMin":1,"bufferMax":4,"poolMin":4,"poolMax":4},"template":template})
    wait("warm",lambda s:len(s["pod"])==4 and s["pool"].get("src")==[4,0])
    for name in pools:
        create("BatchSandbox",name,spec)
        wait("bound-"+name,lambda s:s["sandbox"].get(name,{}).get("phase")=="Succeed" and len(s["sandbox"][name]["pods"])==1)
    initial=wait("initial",lambda s:s["pool"].get("src")==[0,4])
    original={p:initial["sandbox"][p]["pods"][0] for p in pools}
    assert len(set(original.values()))==4
    for name,pod in original.items():
        sb=initial["sandbox"][name]
        assert sb["pool"]==sb["src"]=="src" and not sb["template"]
        k("exec",pod,"--","sh","-c",'printf %s "$1" > /tmp/probe',"probe",name)
    for p in edited:
        create("BatchSandbox",p,spec)
    def live(s):
        return all(s["sandbox"][p]["ack"]==s["sandbox"][p]["gen"] and
            s["sandbox"][p]["phase"]=="Succeed" and s["sandbox"][p]["pods"]==[original[p]] for p in pools)
    before=wait("reapplied",live)
    for p in edited:
        assert before["sandbox"][p]["pool"]=="*" and before["sandbox"][p]["template"]
        assert before["sandbox"][p]["src"]=="src"
    stop()
    start()
    time.sleep(8)
    after=wait("restarted",live)
    for name,pod in original.items():
        assert initial["pod"][pod]==after["pod"][pod]
        check_marker(pod,name)
    for p in pools:
        patch(p,pause=True)
    result=wait("pause",lambda s:all(s["sandbox"][p]["phase"]=="Paused" or s["sandbox"][p]["err"] for p in pools),160)
    errors=[p for p in pools if result["sandbox"][p]["err"]]
    note("failed",errors)
    assert "control" not in errors
    if errors:
        observed=time.monotonic()
        for i in [0,12,35]:
            if i==35:
                stop()
                start()
            time.sleep(max(0,observed+i-time.monotonic()))
            state=snapshot()
            note("observed-"+str(i),state)
            for p in errors:
                if state["sandbox"][p]["phase"]=="Paused":
                    continue
                assert state["pod"][original[p]]==initial["pod"][original[p]]
                assert state["sandbox"][p]["src"]=="src"
                check_marker(original[p],p)
        for p in errors:
            if state["sandbox"][p]["phase"]!="Paused":
                patch(p,poolRef="src",template=None,pause=True)
        result=wait("restored-ref",lambda s:all(s["sandbox"][p]["phase"]=="Paused" for p in pools),160)
    for p in pools:
        assert result["snapshot"][p]["pod"]==original[p]
        assert not result["sandbox"][p]["pool"]
        patch(p,pause=False)
    def replacements(s):
        return {owner:pod for pod,(_,owner,_) in s["pod"].items() if owner in pools and pod!=original[owner]
            and s["sandbox"][owner]["phase"]=="Succeed"
            and json.loads(s["sandbox"][owner]["endpoints"] or '[]')==[s["pod"][pod][2]]}
    resumed=wait("resumed",lambda s:len(replacements(s))==4,120)
    for name,pod in replacements(resumed).items():
        check_marker(pod,name)
    note("file-matches",replacements(resumed))
    k("delete","batchsandboxes.sandbox.opensandbox.io","--all","--wait=false")
    clean=wait("recycled",lambda s:not s["sandbox"] and not s["snapshot"] and len(s["pod"])==4 and s["pool"]["src"]==[4,0])
    note("old-pods-left",sorted(set(initial["all_pods"].values()) & set(clean["all_pods"].values())))
    for p in pools:
        create("BatchSandbox","again-"+p,{"poolRef":"src","replicas":1})
    again=wait("reused",lambda s:len(s["sandbox"])==4 and s["pool"]["src"]==[0,4] and all(
        b["phase"]=="Succeed" and len(b["pods"])==1 for b in s["sandbox"].values()))
    used=[b["pods"][0] for b in again["sandbox"].values()]
    assert len(set(used))==4
    left=[pod for pod in used if k("exec",pod,"--","sh","-c","if test -f /tmp/probe; then echo present; fi").strip()]
    note("old-marker-present",left)
    k("delete","batchsandboxes.sandbox.opensandbox.io","--all","--wait=false")
    wait("refilled",lambda s:not s["sandbox"] and not s["snapshot"] and len(s["pod"])==4 and s["pool"]["src"]==[4,0])
    k("delete","pools.sandbox.opensandbox.io","src","--wait=false")
    wait("clean",lambda s:not any(s.values()))
try:
    run()
finally:
    stop()
