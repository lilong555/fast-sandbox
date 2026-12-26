"""Cold create followed by two immediate-use controls on one disposable kind node."""
import hashlib
import http.client
import json
import os
import re
import subprocess as sp
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

W, E = (Path(os.environ[k]) for k in ("W", "E"))
NATIVE = "127.0.0.1:18080"
HEADER = {"OPEN-SANDBOX-API-KEY": os.environ["NATIVE_API_KEY"], "Content-Type": "application/json"}
NS = "opensandbox-dataplane"
template_file = W / "template-id"
lock = threading.Lock()
allocations = []
phase = "setup"

def emit(event, **info):
    with lock:
        row = json.dumps(dict(unix_ns=time.time_ns(), event=event, trial=phase, **info))
        with (E / "timeline.jsonl").open("a") as fp:
            print(row, file=fp)
        if event != "native" or info.get("method") != "GET":
            print(row, flush=True)

def call(method, path, body=None):
    conn = http.client.HTTPConnection(NATIVE, timeout=45)
    try:
        conn.request(method, "/v1/"+path, json.dumps(body) if body else None, HEADER)
        response = conn.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else {}
    finally:
        conn.close()

def kube(*args):
    return sp.check_output(["kubectl", "-n", NS, "--request-timeout=10s", *args], text=True, timeout=15)

def getcr(kind, name):
    return json.loads(kube("get", kind+".sandbox.fast.io", name, "--ignore-not-found", "-o", "json") or "{}")

def build():
    args = dict(image=(W/"source").read_text().strip(), entrypoint=["/usr/local/bin/envd","-isnotfc","-no-cgroups","-verbose"],
                injectExecd=False, readiness={"probe":"cmd://curl -fsS --max-time 2 http://127.0.0.1:49983/health","warmupSeconds":1},
                format="native", publish="s3://sandbox-images/publish", resourceLimits={"cpu":"1","memory":"512Mi","disk":"4Gi"},
                metadata={"osep0027-run":"cold-"+uuid.uuid4().hex[:12]})
    code, obj = call("POST", "templates", args)
    emit("template_create", status=code, code=obj.get("code"))
    assert code == 201
    tid = obj["templateId"]
    template_file.write_text(tid)
    for attempt in range(240):
        code, obj = call("GET","templates/"+tid)
        status = obj.get("status",{})
        if attempt % 10 == 0:
            emit("template_poll", status=code, state=status.get("phase"))
        if status.get("phase") == "Failed":
            message = str(status.get("message",""))
            emit("template_failed", signals=[k for k in ("snapshot","KVM","pull","OCI","publish","storage","health","kernel","memory","artifact","timeout","failed","permission","error") if k.lower() in message.lower()])
            raise RuntimeError("template failed")
        if status.get("phase")=="Succeeded":
            cr = getcr("sandboxtemplates",tid)
            assert not cr["spec"].get("execd") and not cr["spec"].get("egressMitmCertificate")
            assert cr["spec"]["indexKey"]==tid and obj.get("injectExecd") is False
            assert cr["status"]["manifestRef"] == status["manifestRef"]
            emit("template_ready", template=tid, digest=cr["status"]["artifactDigest"], resources=args["resourceLimits"])
            (W/"built").touch()
            return
        time.sleep(2)
    raise TimeoutError("template")

class Observer(BaseHTTPRequestHandler):
    # One local forward per native request. Record only status, timing and resource identity.
    protocol_version = "HTTP/1.1"
    def log_message(self, *args):
        pass
    def forward(self):
        start = time.monotonic()
        conn = http.client.HTTPConnection(NATIVE, timeout=50)
        try:
            data = self.rfile.read(int(self.headers.get("Content-Length","0")))
            headers = {k:v for k,v in self.headers.items() if k.lower() not in ("host","accept-encoding","connection")}
            conn.request(self.command, self.path, data, headers)
            r = conn.getresponse()
            result = r.read()
            obj = json.loads(result) if result else {}
            ident = obj.get("id")
            if self.command=="POST" and r.status==202 and ident:
                allocations.append(ident)
            emit("native", method=self.command, path=self.path.split("?")[0], sandbox=ident, status=r.status,
                 state=(obj.get("status") or {}).get("state") if isinstance(obj.get("status"),dict) else None,
                 elapsed_ms=round((time.monotonic()-start)*1000,2))
            self.send_response(r.status)
            for key, value in r.getheaders():
                if key.lower() not in ("date","server","transfer-encoding","connection","content-length"):
                    self.send_header(key,value)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)
        finally:
            conn.close()
    do_GET = do_POST = do_DELETE = forward

def dart():
    out = sp.check_output(["kubectl","-n","opensandbox-system","exec","daemonset/firecracker-runtime","--",
                           "curl","-fsS","--noproxy","*","http://127.0.0.1:8147/metrics"], text=True,timeout=15)
    emit("dart", counters=dict(re.findall(r'^dart_block_source_total\{source="(cache|peer|origin)"\}\s+(\S+)',out,re.M)))

def check_gone(ident):
    start = time.monotonic()
    for _ in range(50):
        status = call("GET","sandboxes/"+ident)[0]
        cr = getcr("sandboxes",ident)
        alive = sp.run(["pgrep","-x","firecracker"],stdout=sp.DEVNULL).returncode==0
        if status==404 and not cr and not alive:
            emit("reclaimed", sandbox=ident, native=status, cr=False, firecracker=False,
                 elapsed_ms=round((time.monotonic()-start)*1000))
            return
        time.sleep(.25)
    emit("cleanup_failed", sandbox=ident, native=status, cr=bool(cr), firecracker=alive)
    raise RuntimeError("cleanup")

def trial():
    from e2b import Sandbox
    marker = uuid.uuid4().hex
    started = time.monotonic()
    before = len(allocations)
    instance = None
    stage = "create"
    emit("sdk_start")
    try:
        instance = Sandbox.create(template="base", api_key=os.environ["SHIM_API_KEY"],
            api_url="http://127.0.0.1:24981/compat/e2b", sandbox_url="http://127.0.0.1:24982",
            http_version="1.1", retries=0, timeout=120, metadata={"osep0027-run":marker})
        elapsed = time.monotonic()-started
        stage = "command"
        result = instance.commands.run("id -un")
        emit("sdk_created", elapsed_s=round(elapsed,4), sandbox=instance.sandbox_id, command_exit=result.exit_code)
        assert (result.stdout.strip(), result.exit_code)==("ubuntu",0)
        stage = "files"
        directory = "/home/ubuntu/e2b-"+marker
        assert instance.commands.run("mkdir -m 700 "+directory).exit_code == 0
        for data in (marker,"ok"):
            instance.files.write(directory+"/file",data)
            assert instance.files.read(directory+"/file")==data
        emit("sdk_loop_ok")
        return True
    except Exception as exc:
        emit("sdk_failed", elapsed_s=round(time.monotonic()-started,4), stage=stage, error=type(exc).__name__)
        return False
    finally:
        if instance:
            emit("sdk_kill", ok=instance.kill())
        assert len(allocations)==before+1, "expected one known native allocation"
        check_gone(allocations[-1])

def stop(proc):
    proc.terminate()
    proc.wait(timeout=5)

def probe():
    global phase
    tid = template_file.read_text()
    config = dict(compat_prefix="/compat/e2b",native_api_url="http://127.0.0.1:18082/v1",adapter_id="osep0027-lab",
        domain="osep0027.invalid",hmac_key_version="v1",timeout_min_seconds=60,timeout_default_seconds=300,
        timeout_max_seconds=3600,templates=[dict(template_id="base",native_template_id=tid,revision="e9-probe-p01",
        default_user="ubuntu",expected_envd_version="0.8.0")],adapter_api_key={"env":"SHIM_API_KEY"},
        native_api_key={"env":"NATIVE_API_KEY"},hmac_key={"env":"SHIM_HMAC_KEY"})
    cfg = W/"config.json"
    cfg.write_text(json.dumps(config))
    with ExitStack() as stack:
        proxy = stack.enter_context(ThreadingHTTPServer(("127.0.0.1",18082),Observer))
        threading.Thread(target=proxy.serve_forever,daemon=True).start()
        stack.callback(proxy.shutdown)
        for role,port in [("adapter",24981),("router",24982)]:
            out = stack.enter_context((W/(role+".log")).open("w"))
            p = sp.Popen([W/"shim",role,"--config",cfg,"--listen","127.0.0.1:"+str(port)],stdout=out,stderr=out)
            stack.callback(stop,p)
            time.sleep(.4)
            assert p.poll() is None, role
        key=hashlib.sha256(tid.encode()).hexdigest()
        manifest="/var/lib/fast-sandbox/control-plane/firecracker/images/"+key+"/manifest.json"
        def cached():
            return sp.run(["sudo","test","-s",manifest]).returncode==0
        assert not cached(), "template already cached"
        phase="cold"
        dart()
        cold=trial()
        dart()
        for _ in range(180):
            if cached():
                break
            time.sleep(1)
        emit("cache_state", committed=cached())
        assert cached()
        dart()
        passes=[]
        for phase in ("warm1","warm2"):
            passes.append(trial())
        dart()
        emit("summary",cold=cold,warm=passes)
        assert all(passes)
        if not cold:
            assert "error_code=sandbox_readiness_failed" in (W/"adapter.log").read_text()

if __name__=="__main__":
    if sys.argv[1]=="build":
        build()
    elif sys.argv[1]=="probe":
        probe()
    elif sys.argv[1]=="clean" and template_file.exists():
        emit("template_delete",status=call("DELETE","templates/"+template_file.read_text())[0])
