"""Compare readiness, request and lifetime timers on clean one-slot Kind deployments."""

import datetime as dt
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
HEADER = {
    "OPEN-SANDBOX-API-KEY": os.environ["NATIVE_API_KEY"],
    "Content-Type": "application/json",
}
NS = "opensandbox-dataplane"
template_file = W / "template-id"
lock = threading.Lock()
allocations = []
cr_uids = {}
state_root = Path("/var/lib/fast-sandbox/control-plane/firecracker")
phase = "setup"
variant = os.environ["PROFILE"]
assert variant in ("default", "readiness", "paired")


def emit(event, **info):
    with lock:
        row = json.dumps(dict(unix_ns=time.time_ns(), event=event, trial=phase, **info))
        with (E / "timeline.jsonl").open("a") as fp:
            print(row, file=fp)
        if event != "native" or info.get("method") != "GET" or info.get("status", 200) >= 400:
            print(row, flush=True)


def error_code(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", value):
        return value


def decode(data, status, method, path):
    try:
        obj = json.loads(data) if data else {}
    except (ValueError, UnicodeDecodeError):
        emit(
            "native_format_error",
            method=method,
            path=path.split("?")[0],
            status=status,
            length=len(data),
        )
        return {}
    if not isinstance(obj, dict):
        return {}
    if status >= 400:
        detail = obj.get("detail", obj)
        codes = [
            error_code(v.get("code") or v.get("type"))
            for v in (detail if isinstance(detail, list) else [detail])
            if isinstance(v, dict)
        ]
        emit(
            "native_error",
            method=method,
            path=path.split("?")[0],
            status=status,
            codes=codes[:6],
        )
    return obj


def call(method, path, body=None):
    conn = http.client.HTTPConnection(NATIVE, timeout=45)
    try:
        conn.request(method, "/v1/" + path, json.dumps(body) if body else None, HEADER)
        response = conn.getresponse()
        data = response.read()
        return response.status, decode(data, response.status, method, path)
    except Exception as exc:
        emit("native_io", method=method, path=path, error=type(exc).__name__)
        raise
    finally:
        conn.close()


def kube(*args):
    return sp.check_output(
        ["kubectl", "-n", NS, "--request-timeout=10s", *args], text=True, timeout=15
    )


def getcr(kind, name):
    return json.loads(
        kube("get", kind + ".sandbox.fast.io", name, "--ignore-not-found", "-o", "json") or "{}"
    )


def build():
    args = dict(
        image=(W / "source").read_text().strip(),
        entrypoint=["/usr/local/bin/envd", "-isnotfc", "-no-cgroups", "-verbose"],
        injectExecd=False,
        readiness={
            "probe": "cmd://curl -fsS --max-time 2 http://127.0.0.1:49983/health",
            "warmupSeconds": 1,
        },
        format="native",
        publish="s3://sandbox-images/publish",
        resourceLimits={"cpu": "1", "memory": "512Mi", "disk": "8Gi"},
        metadata={"osep0027-run": "cold-" + uuid.uuid4().hex[:12]},
    )
    code, obj = call("POST", "templates", args)
    emit("template_create", status=code, code=obj.get("code"))
    assert code == 201
    tid = obj["templateId"]
    template_file.write_text(tid)
    for attempt in range(240):
        code, obj = call("GET", "templates/" + tid)
        status = obj.get("status", {})
        if attempt % 10 == 0:
            emit("template_poll", status=code, state=status.get("phase"))
        if status.get("phase") == "Failed":
            message = str(status.get("message", ""))
            emit(
                "template_failed",
                signals=[
                    k
                    for k in (
                        "snapshot",
                        "KVM",
                        "pull",
                        "OCI",
                        "publish",
                        "storage",
                        "health",
                        "kernel",
                        "memory",
                        "artifact",
                        "timeout",
                        "failed",
                        "permission",
                        "error",
                    )
                    if k.lower() in message.lower()
                ],
            )
            raise RuntimeError("template failed")
        if status.get("phase") == "Succeeded":
            cr = getcr("sandboxtemplates", tid)
            assert not cr["spec"].get("execd") and not cr["spec"].get("egressMitmCertificate")
            assert cr["spec"]["indexKey"] == tid and obj.get("injectExecd") is False
            assert cr["status"]["manifestRef"] == status["manifestRef"]
            emit(
                "template_ready",
                template=tid,
                digest=cr["status"]["artifactDigest"],
                resources=args["resourceLimits"],
            )
            (W / "built").touch()
            return
        time.sleep(2)
    raise TimeoutError("template")


class Observer(BaseHTTPRequestHandler):
    # One local forward per native request. Record only status, timing and resource identity.
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def forward(self):
        start = time.monotonic()
        conn = http.client.HTTPConnection(NATIVE, timeout=50)
        try:
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in ("host", "accept-encoding", "connection")
            }
            conn.request(self.command, self.path, data, headers)
            r = conn.getresponse()
            result = r.read()
            obj = decode(result, r.status, self.command, self.path)
            ident = obj.get("id")
            if self.command == "POST" and r.status == 202 and ident:
                allocations.append(ident)
            emit(
                "native",
                method=self.command,
                path=self.path.split("?")[0],
                sandbox=ident,
                status=r.status,
                state=(obj.get("status") or {}).get("state")
                if isinstance(obj.get("status"), dict)
                else None,
                elapsed_ms=round((time.monotonic() - start) * 1000, 2),
            )
            self.send_response(r.status)
            for key, value in r.getheaders():
                if key.lower() not in (
                    "date",
                    "server",
                    "transfer-encoding",
                    "connection",
                    "content-length",
                ):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)
        except Exception as exc:
            emit(
                "observer_io",
                method=self.command,
                path=self.path.split("?")[0],
                error=type(exc).__name__,
            )
            self.close_connection = True
        finally:
            conn.close()

    do_GET = do_POST = do_DELETE = forward


def dart():
    out = sp.check_output(
        [
            "kubectl",
            "-n",
            "opensandbox-system",
            "exec",
            "daemonset/firecracker-runtime",
            "--",
            "curl",
            "-fsS",
            "--noproxy",
            "*",
            "http://127.0.0.1:8147/metrics",
        ],
        text=True,
        timeout=15,
    )
    emit(
        "dart",
        counters=dict(
            re.findall(
                r'^dart_block_source_total\{source="(cache|peer|origin)"\}\s+(\S+)',
                out,
                re.M,
            )
        ),
    )


def watch_cr(proc):
    for line in proc.stdout:
        fields = line.strip().split(" ")
        if len(fields) != 8:
            continue
        action, name, uid, version, runtime, plane, ready, deleting = fields
        cr_uids[name] = uid
        emit(
            "cr",
            action=action,
            sandbox=name,
            uid=uid,
            resource_version=version,
            runtime=runtime,
            plane=plane,
            ready=ready,
            deleting=deleting,
        )


def start_watch(stack):
    template = '{{.type}} {{with .object}}{{.metadata.name}} {{.metadata.uid}} {{.metadata.resourceVersion}} {{or .status.runtime.state "-"}} {{or .status.dataPlane.state "-"}} {{range .status.conditions}}{{if eq .type "Ready"}}{{.status}}{{end}}{{end}} {{if .metadata.deletionTimestamp}}yes{{else}}no{{end}}{{end}}{{"\\n"}}'
    proc = sp.Popen(
        [
            "kubectl",
            "-n",
            NS,
            "get",
            "sandboxes.sandbox.fast.io",
            "--watch",
            "--output-watch-events",
            "-o",
            "go-template=" + template,
        ],
        stdout=sp.PIPE,
        text=True,
    )
    reader = threading.Thread(target=watch_cr, args=(proc,), daemon=True)
    reader.start()
    stack.callback(reader.join, 3)
    stack.callback(stop, proc)
    return proc


def check_gone(ident):
    start = time.monotonic()
    sample_at = 0.0
    for _ in range(900):
        age = time.monotonic() - start
        if age > 275:
            break
        status = call("GET", "sandboxes/" + ident)[0]
        cr = getcr("sandboxes", ident)
        alive = sp.run(["pgrep", "-x", "firecracker"], stdout=sp.DEVNULL).returncode == 0
        uid = cr_uids.get(ident) or cr.get("metadata", {}).get("uid")
        if uid:
            cr_uids[ident] = uid
        dirs = sp.check_output(
            [
                "sudo",
                "find",
                str(state_root),
                "-maxdepth",
                "3",
                "-type",
                "d",
                "-printf",
                "%P\n",
            ],
            text=True,
        ).splitlines()
        state = any(d.startswith("sandboxes/") for d in dirs)
        jail = any(d.startswith("jails/") and d.count("/") == 2 for d in dirs)
        if age >= sample_at:
            emit(
                "pending_cleanup",
                age_s=round(age, 3),
                native=status,
                cr=bool(cr),
                firecracker=alive,
                state_dir=state,
                jail=jail,
            )
            sample_at += 10
        if status == 404 and not cr and not alive and not state and not jail:
            emit(
                "reclaimed",
                sandbox=ident,
                native=status,
                cr=False,
                firecracker=False,
                state_dir=state,
                jail=jail,
                uid=uid,
                elapsed_ms=round((time.monotonic() - start) * 1000),
            )
            return
        time.sleep(0.25)
    emit(
        "cleanup_failed",
        sandbox=ident,
        native=status,
        cr=bool(cr),
        firecracker=alive,
        state_dir=state,
        jail=jail,
        uid=uid,
    )
    if status == 200 and ident in allocations:
        emit("teardown_fallback", status=call("DELETE", "sandboxes/" + ident)[0])
    raise RuntimeError("cleanup")


def trial():
    from e2b import Sandbox

    marker = uuid.uuid4().hex
    started = time.monotonic()
    before = len(allocations)
    instance = None
    stage = "create"
    extra = {"request_timeout": 190} if variant == "paired" else {}
    emit(
        "sdk_start",
        profile=variant,
        sdk_request_s=extra.get("request_timeout", 60),
        readiness_s=30 if variant == "default" else 165,
        lifetime_s=240,
    )
    try:
        instance = Sandbox.create(
            template="base",
            api_key=os.environ["SHIM_API_KEY"],
            api_url="http://127.0.0.1:24981/compat/e2b",
            sandbox_url="http://127.0.0.1:24982",
            http_version="1.1",
            retries=0,
            **extra,
            timeout=240,
            metadata={"osep0027-run": marker},
        )
        elapsed = time.monotonic() - started
        stage = "inspect"
        status, current = call("GET", "sandboxes/" + instance.sandbox_id)
        assert status == 200
        expire = dt.datetime.fromisoformat(current["expiresAt"].replace("Z", "+00:00"))
        created = dt.datetime.fromisoformat(current["createdAt"].replace("Z", "+00:00"))
        emit(
            "budget",
            remaining_s=round((expire - dt.datetime.now(dt.timezone.utc)).total_seconds(), 3),
            allocated_lifetime_s=round((expire - created).total_seconds(), 3),
            elapsed_s=round(elapsed, 3),
        )
        stage = "command"
        result = instance.commands.run("id -un")
        emit(
            "sdk_created",
            elapsed_s=round(elapsed, 4),
            sandbox=instance.sandbox_id,
            command_exit=result.exit_code,
        )
        assert (result.stdout.strip(), result.exit_code) == ("ubuntu", 0)
        stage = "files"
        directory = "/home/ubuntu/e2b-" + marker
        assert instance.commands.run("mkdir -m 700 " + directory).exit_code == 0
        for data in (marker, "ok"):
            instance.files.write(directory + "/file", data)
            assert instance.files.read(directory + "/file") == data
        emit("sdk_loop_ok")
        return True
    except Exception as exc:
        emit(
            "sdk_failed",
            elapsed_s=round(time.monotonic() - started, 4),
            stage=stage,
            error=type(exc).__name__,
        )
        if stage != "create":
            raise RuntimeError("operation after create failed") from None
        return False
    finally:
        if instance:
            killed = instance.kill()
            emit("sdk_kill", ok=killed)
            assert killed, "SDK kill returned false"
        assert len(allocations) == before + 1, "expected one known native allocation"
        check_gone(allocations[-1])


def stop(proc):
    proc.terminate()
    proc.wait(timeout=5)


def parse_logs():
    raw = W / "adapter.log"
    if not raw.exists():
        return []
    events = []
    for line in raw.read_text(errors="replace").splitlines():
        if "e2b_request" not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            obj = dict(re.findall(r'(\w+)=("[^"]*"|[^\s]+)', line))
        if obj.get("msg") != "e2b_request":
            continue
        event = {
            k: v
            for k, v in obj.items()
            if k
            in (
                "time",
                "operation",
                "outcome",
                "status",
                "duration_ms",
                "sandbox_id",
                "error_code",
                "admission_revoked",
                "native_delete",
            )
            and error_code(str(v))
        }
        stages = obj.get("stages_ms")
        if isinstance(stages, dict):
            event["stages_ms"] = {
                k: v
                for k, v in stages.items()
                if k
                in (
                    "allocate",
                    "wait_running",
                    "endpoint",
                    "envd_init",
                    "verify",
                    "admission",
                    "cleanup",
                )
                and isinstance(v, (int, float))
            }
        events.append(event)
    return events


def wait_healthy(port, proc):
    for _ in range(30):
        if proc.poll() is not None:
            emit("shim_start_failed", port=port, exit=proc.returncode)
            raise RuntimeError("shim startup")
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            c.request("GET", "/healthz")
            if c.getresponse().status == 200:
                return
        except OSError:
            pass
        finally:
            c.close()
        time.sleep(0.1)
    raise RuntimeError("shim health")


def probe():
    global phase
    tid = template_file.read_text()
    config = dict(
        compat_prefix="/compat/e2b",
        native_api_url="http://127.0.0.1:18082/v1",
        adapter_id="osep0027-lab",
        domain="osep0027.invalid",
        hmac_key_version="v1",
        timeout_min_seconds=60,
        timeout_default_seconds=300,
        timeout_max_seconds=3600,
        templates=[
            dict(
                template_id="base",
                native_template_id=tid,
                revision="e9-probe-p01",
                default_user="ubuntu",
                expected_envd_version="0.8.0",
            )
        ],
        adapter_api_key={"env": "SHIM_API_KEY"},
        native_api_key={"env": "NATIVE_API_KEY"},
        hmac_key={"env": "SHIM_HMAC_KEY"},
    )
    cfg = W / "config.json"
    cfg.write_text(json.dumps(config))
    with ExitStack() as stack:
        proxy = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 18082), Observer))
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        stack.callback(proxy.shutdown)
        watcher = start_watch(stack)
        timed = (W / "timed").is_file()
        assert timed
        emit(
            "shim",
            mode="timed" if timed else "split",
            digest=hashlib.sha256((W / ("timed" if timed else "shim")).read_bytes()).hexdigest(),
        )
        out = stack.enter_context((W / "adapter.log").open("w"))
        params = [W / "timed", "--config", cfg]
        if variant != "default":
            params += ["--ready", "165s"]
        p = sp.Popen(params, stdout=out, stderr=out)
        stack.callback(stop, p)
        wait_healthy(24981, p)
        wait_healthy(24982, p)
        key = hashlib.sha256(tid.encode()).hexdigest()
        manifest = state_root / "images" / key / "manifest.json"

        def cached():
            return sp.run(["sudo", "test", "-s", manifest]).returncode == 0

        assert not cached(), "template already cached"
        phase = "cold"
        dart()
        cold = trial()
        dart()
        emit("after_attempt", result=cold, cached=cached(), elapsed_ns=time.time_ns())
        for _ in range(245):
            if cached():
                break
            time.sleep(1)
        emit(
            "cache_state",
            committed=cached(),
            mtime=sp.check_output(["sudo", "stat", "-c", "%y", manifest], text=True).strip()
            if cached()
            else None,
        )
        if not cached():
            emit(
                "cache_path_missing",
                candidates=sp.check_output(
                    ["sudo", "find", "/var/lib/fast-sandbox", "-name", "manifest.json"], text=True
                ).splitlines()[:6],
            )
        assert cached()
        cached_manifest = json.loads(sp.check_output(["sudo", "cat", manifest]))
        files = cached_manifest.get("files", {})
        emit(
            "cache_files",
            firecracker=cached_manifest.get("compatibility", {}).get("firecrackerVersion"),
            guest_kernel=cached_manifest.get("kernel", {}).get("version"),
            source_digest=cached_manifest.get("lineage", {}).get("imageDigest"),
            file_bytes={key: value.get("sizeBytes") for key, value in files.items()},
        )
        dart()
        passes = []
        for phase in ("warm1", "warm2"):
            passes.append(trial())
        dart()
        emit("summary", cold=cold, warm=passes, cr_watch_alive=watcher.poll() is None)
        assert watcher.poll() is None
        assert all(passes)
        rows = [row for row in parse_logs() if row["operation"] == "create"]
        assert len(rows) == 3 and len(set(allocations)) == 3
        assert rows[0]["status"] in (201, 503)
        if cold:
            assert rows[0]["status"] == 201
        assert all(row["status"] == 201 for row in rows[1:])
        if rows[0]["status"] == 503:
            assert rows[0]["native_delete"] in ("accepted", "confirmed", "absent")
        print("CHECKED", json.dumps(rows), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build()
    elif sys.argv[1] == "probe":
        probe()
    elif sys.argv[1] == "logs":
        for row in parse_logs():
            print(json.dumps(row))
    elif sys.argv[1] == "clean" and template_file.exists():
        emit(
            "template_delete",
            status=call("DELETE", "templates/" + template_file.read_text())[0],
        )
