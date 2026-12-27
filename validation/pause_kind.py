"""Exercise a pool edit, pause, snapshot and resume with live Kubernetes Pods."""
import json
import os
import subprocess
import time
from pathlib import Path

phase = os.environ["SCENARIO"]
log = Path(os.environ["RUNNER_TEMP"]) / "manager.log"
pools = ["src1", "src2", "src3", "control"]
edited = pools[:3]
t0 = time.monotonic()
process = None

def note(label, obj):
    print(round(time.monotonic() - t0, 2), label, json.dumps(obj, sort_keys=True), flush=True)

def k(*args, body=None):
    result = subprocess.run(["kubectl", "-n", "default", *args], capture_output=True, text=True, timeout=45, input=json.dumps(body) if body else None)
    if result.returncode:
        raise RuntimeError([args, result.stderr])
    return result.stdout

def create(kind, name, spec):
    k("create", "-f", "-", body={"apiVersion":"sandbox.opensandbox.io/v1alpha1", "kind":kind, "metadata":{"name":name}, "spec":spec})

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
    info = {"pod":{}, "sandbox":{}, "pool":{}, "snapshot":{}}
    for o in json.loads(k("get", "pools.sandbox.opensandbox.io,batchsandboxes.sandbox.opensandbox.io,pods,sandboxsnapshots.sandbox.opensandbox.io", "-o", "json"))["items"]:
        meta = o["metadata"]
        name = meta["name"]
        a = meta.get("annotations", {})
        st = o.get("status", {})
        spec = o.get("spec", {})
        reasons = {x["type"]:x.get("reason") for x in st.get("conditions",[]) if x.get("status")=="True"}
        if o["kind"]=="Pod" and meta.get("labels",{}).get("probe"):
            if "Ready" in reasons and not meta.get("deletionTimestamp"):
                info["pod"][name] = [meta["uid"],meta.get("ownerReferences",[{}])[0].get("name"),st.get("podIP")]
        elif o["kind"]=="BatchSandbox":
            alloc=json.loads(a.get("sandbox.opensandbox.io/alloc-status","{}"))
            info["sandbox"][name]=dict(phase=st.get("phase"),pool=spec.get("poolRef"),gen=meta["generation"],ack=st.get("pauseObservedGeneration"),intent=spec.get("pause"),pods=alloc.get("pods") or [],src=alloc.get("poolRef"),err=reasons.get("PauseFailed"),endpoints=a.get("sandbox.opensandbox.io/endpoints"))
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
    start()
    for name in pools+["target"]:
        create("Pool",name,{"capacitySpec":{"bufferMin":1,"bufferMax":1,"poolMin":1,"poolMax":1},"template":{"metadata":{"labels":{"probe":name}},"spec":{"automountServiceAccountToken":False,"terminationGracePeriodSeconds":1,"containers":[{"name":"main","image":"busybox:1.37.0","imagePullPolicy":"IfNotPresent","command":["sh","-c","exec sleep 1800"]}]}}})
    wait("warm",lambda s:len(s["pod"])==5)
    for name in pools:
        create("BatchSandbox",name,{"poolRef":name,"replicas":1})
    initial=wait("initial",lambda s:all(s["sandbox"].get(p,{}).get("phase")=="Succeed" and len(s["sandbox"][p]["pods"])==1 for p in pools))
    original={p:initial["sandbox"][p]["pods"][0] for p in pools}
    for name,pod in original.items():
        k("exec",pod,"--","sh","-c",'printf %s "$1" > /tmp/probe',"probe",name)
    for p in edited:patch(p,poolRef="target")
    before=wait("edited",lambda s:all(s["sandbox"][p]["ack"]==s["sandbox"][p]["gen"] and s["sandbox"][p]["phase"]=="Succeed" for p in pools))
    for name,pod in original.items():
        assert initial["pod"][pod]==before["pod"][pod]
        check_marker(pod,name)
    for p in pools:patch(p,pause=True)
    result=wait("pause result",lambda s:all(s["sandbox"][p]["phase"]=="Paused" or s["sandbox"][p]["err"] for p in pools),160)
    errors=[p for p in pools if result["sandbox"][p]["err"]]
    note("pause failures",errors)
    if errors:
        for p in errors:
            if original[p] in result["pod"]: check_marker(original[p],p)
        time.sleep(10)
        note("ten seconds later",snapshot())
        stop()
        start()
        time.sleep(10)
        note("after restart",snapshot())
        for p in errors:
            if p in edited:patch(p,poolRef=p)
        result=wait("after restoring poolRef",lambda s:all(s["sandbox"][p]["phase"]=="Paused" for p in pools),115)
    for p in pools:
        assert result["snapshot"][p]["pod"]==original[p]
        assert not result["sandbox"][p]["pool"]
        patch(p,pause=False)
    def replacements(s):
        return {owner:pod for pod,(_,owner,_) in s["pod"].items() if owner in pools and pod!=original[owner] and pod.startswith(owner+"-") and s["sandbox"][owner]["phase"]=="Succeed" and json.loads(s["sandbox"][owner]["endpoints"] or '[]')==[s["pod"][pod][2]]}
    resumed=wait("resumed",lambda s:len(replacements(s))==4,100)
    for name,pod in replacements(resumed).items():
        check_marker(pod,name)
    note("verified resumed files",replacements(resumed))
    k("delete","batchsandboxes.sandbox.opensandbox.io","--all","--wait=false")
    wait("cleanup",lambda s:not s["sandbox"] and not s["snapshot"] and len(s["pod"])==5 and all(s["pool"][p]==[1,0] for p in pools+["target"]))
try:
    run()
finally:
    stop()
