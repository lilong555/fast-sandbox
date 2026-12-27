"""Exercise a pool edit, controller restart and reallocation with live Kubernetes Pods."""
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
        process = subprocess.Popen([os.environ["RUNNER_TEMP"] + "/manager","--health-probe-bind-address=127.0.0.1:18333"], stdout=f, stderr=subprocess.STDOUT)
    note("manager started", process.pid)

def stop():
    if process is not None and process.poll() is None:
        process.terminate()
        process.wait(timeout=25)
        note("manager stopped", process.returncode)

def snapshot():
    if process.poll() is not None:
        raise RuntimeError("manager exited")
    info = {"pod":{}, "sandbox":{}, "pool":{}}
    for o in json.loads(k("get", "pools.sandbox.opensandbox.io,batchsandboxes.sandbox.opensandbox.io,pods", "-o", "json"))["items"]:
        meta = o["metadata"]
        name = meta["name"]
        a = meta.get("annotations", {})
        st = o.get("status", {})
        if o["kind"] == "Pod":
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in st.get("conditions", []))
            if ready and not meta.get("deletionTimestamp"):
                info["pod"][name] = meta["uid"]
        elif o["kind"] == "BatchSandbox":
            alloc = json.loads(a.get("sandbox.opensandbox.io/alloc-status", "{}"))
            info["sandbox"][name] = {"pods":alloc.get("pods") or [], "source":alloc.get("poolRef"), "spec":o["spec"]["poolRef"], "phase":st.get("phase"), "ep":a.get("sandbox.opensandbox.io/endpoints")}
        elif o["kind"] == "Pool":
            info["pool"][name] = [st.get("available",0),st.get("allocated",0)]
    return info

def wait(fn, timeout=70):
    deadline = time.monotonic() + timeout
    while True:
        state = snapshot()
        if fn(state):
            return state
        if time.monotonic() > deadline:
            note("timeout", state)
            raise RuntimeError("convergence timed out")
        time.sleep(0.7)

def ids(state, name):
    return state["sandbox"].get(name,{}).get("pods",[])

def run():
    start()
    for p in pools+["target"]:
        create("Pool", p, {"capacitySpec":{"bufferMin":1,"bufferMax":1,"poolMin":1,"poolMax":1}, "template":{"metadata":{"labels":{"probe":p}},"spec":{"terminationGracePeriodSeconds":1, "containers":[{"name":"main","image":os.environ["PAUSE"],"imagePullPolicy":"IfNotPresent"}]}}})
    wait(lambda s: len(s["pod"]) == 5)
    for p in pools:
        create("BatchSandbox",p,{"poolRef":p,"replicas":1})
    initial=wait(lambda s: all(len(ids(s,p))==1 and ids(s,p)[0] in s["pod"] and s["pool"][p][1]==1 for p in pools))
    note("initial",initial)
    original={p:ids(initial,p)[0] for p in pools}
    for p in edited:
        k("patch","batchsandboxes.sandbox.opensandbox.io",p,"--type=merge","-p",json.dumps({"spec":{"poolRef":"target"}}))
    time.sleep(8)
    note("after edit",snapshot())
    stop()
    start()
    time.sleep(7)
    note("after restart",snapshot())
    for p in pools:
        create("BatchSandbox","next-"+p,{"poolRef":p,"replicas":1})
    began = time.monotonic()
    observations=[]
    for delay in [3,12,26]:
        time.sleep(max(0,delay-(time.monotonic()-began)))
        s=snapshot()
        kept=[p for p in pools if s["pod"].get(original[p])==initial["pod"][original[p]] and ids(s,p)==[original[p]]]
        shared=[p for p in kept if original[p] in ids(s,"next-"+p)]
        served=[p for p in pools if ids(s,"next-"+p)]
        note("load", {"elapsed":round(time.monotonic()-began,2),"kept":kept,"shared":shared,"served":served,"state":s})
        observations.append((kept,shared,served))
    note("outcomes",{"case":phase,"observations":observations})
    assert all("control" in kept and "control" not in served for kept,_,served in observations)
    if phase in ("standalone","effective"):
        assert all(kept==pools and not served for kept,_,served in observations)
        assert all(s["sandbox"][p]["source"]==p for p in edited)
        k("delete","batchsandboxes.sandbox.opensandbox.io",*pools,"--wait=false")
        fresh=wait(lambda s: all(p not in s["sandbox"] and original[p] not in s["pod"] and len(ids(s,"next-"+p))==1 and ids(s,"next-"+p)[0] in s["pod"] and ids(s,"next-"+p)[0]!=original[p] for p in pools))
        note("after handback",fresh)
        k("delete","batchsandboxes.sandbox.opensandbox.io","--all","--wait=false")
        note("after cleanup",wait(lambda s: not s["sandbox"] and all(s["pool"][p]==[1,0] for p in pools)))
try:
    run()
finally:
    stop()
