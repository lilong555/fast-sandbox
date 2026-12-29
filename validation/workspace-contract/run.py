"""Observe two clients against a disposable, loopback-only OpenSandbox Docker runtime."""

import contextlib
import copy
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qs

CASE = json.loads(Path("case.json").read_text())
API = 18731
KEY = os.environ["CASE_KEY"]
AUTH = {"OPEN-SANDBOX-API-KEY": KEY}
IGNORE = {
    "host",
    "connection",
    "content-length",
    "accept-encoding",
    "transfer-encoding",
    "proxy-connection",
}
END = {"error", "execution_complete"}


class ProbePending(Exception):
    pass


def line_for(exc):
    frame = exc.__traceback__
    while frame.tb_next:
        frame = frame.tb_next
    return frame.tb_lineno


def request(port, method, route, payload=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
    try:
        conn.request(method, route, payload, headers or {}, encode_chunked=isinstance(payload, list))
        response = conn.getresponse()
        return (
            response.status,
            response.read(),
            [(k, v) for k, v in response.getheaders() if k.lower() not in IGNORE | {"content-encoding"}],
        )
    finally:
        conn.close()


def endpoint(value):
    parsed = urlsplit(value if "://" in value else "http://" + value)
    assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port
    assert parsed.path.rstrip("/") in ("", "/proxy/44772") and not parsed.query
    return parsed.port, parsed.path.rstrip("/")


def containers(sid):
    lines = subprocess.check_output(
        ["docker", "ps", "-aq", "--filter", "label=opensandbox.io/id=" + sid], text=True, timeout=10
    ).splitlines()
    return len(lines)


class Session:
    def __init__(self):
        self.sid = None
        self.mode = "raw"
        self.wire = []
        self.before = None
        self.destination = None
        self.errors = []

    @property
    def route(self):
        assert self.sid and re.fullmatch("[a-zA-Z0-9-]{1,80}", self.sid)
        return "/v1/sandboxes/" + self.sid

    def ready(self):
        until = time.monotonic() + 27
        while time.monotonic() < until:
            status, body, _ = request(API, "GET", self.route, headers=AUTH)
            if status == 200:
                info = json.loads(body)
                assert info["id"] == self.sid
                code, raw, _ = request(API, "GET", self.route + "/endpoints/44772", headers=AUTH)
                if code == 200:
                    ep = json.loads(raw)
                    port, prefix = endpoint(ep["endpoint"])
                    try:
                        live, _, _ = request(port, "GET", prefix + "/ping", headers=ep.get("headers") or {})
                    except (OSError, http.client.HTTPException):
                        live = 0
                    if 200 <= live < 300 and containers(self.sid):
                        self.before = status
                        return
            time.sleep(0.15)
        raise TimeoutError("readiness")

    def after(self):
        end = time.monotonic() + 25
        while time.monotonic() < end:
            status, _, _ = request(API, "GET", self.route, headers=AUTH)
            n = containers(self.sid)
            if status == 404 and n == 0:
                return dict(before=self.before, after=status, remaining_containers=n)
            time.sleep(0.25)
        raise TimeoutError("cleanup")

    def dispatch(self, plane, method, path, content, headers):
        loc = urlsplit(path)
        assert not loc.scheme and not loc.netloc
        if plane == "lifecycle" and path == "/_ready" and method == "GET":
            self.ready()
            return 200, b"ready", []
        if plane == "lifecycle":
            assert path.startswith("/v1/sandboxes")
            target = API
            route = loc.path
            if self.sid:
                assert route == self.route or route.startswith(self.route + "/")
                route = route.replace(self.sid, "{id}")
            assert route in (
                "/v1/sandboxes",
                "/v1/sandboxes/{id}",
                "/v1/sandboxes/{id}/endpoints/44772",
                "/v1/sandboxes/{id}/endpoints/18080",
            )
        else:
            target, prefix = self.destination
            assert loc.path.startswith(prefix + "/")
            route = loc.path[len(prefix) :]
            assert route in ("/ping", "/files/download", "/files/upload", "/command")
        result = dict(plane=plane, method=method, route=route)
        if route == "/files/upload":
            result["framing"] = "chunked" if isinstance(content, list) else "content-length"
            form = b"".join(content) if isinstance(content, list) else content
            key = b'Content-Disposition: form-data; name="metadata"'
            meta = next(line for line in form.splitlines() if line.startswith(key))
            result["metadata_filename"] = b"filename=" in meta
            if self.mode in ("metadata", "both"):
                assert isinstance(content, bytes) and meta == key and content.count(key) == 1
                content = content.replace(key, key + b'; filename="metadata"', 1)
                result["added_filename"] = True
        self.wire.append(result)
        try:
            status, body, reply = request(target, method, path, content, headers)
        except (ConnectionError, http.client.RemoteDisconnected) as exc:
            if route != "/ping":
                raise
            result["transport"] = type(exc).__name__
            raise ProbePending from exc
        result["status"] = status
        if route == "/files/upload" and status == 400:
            result["missing_metadata"] = b"metadata file is missing" in body
        if 200 <= status < 300:
            if route == "/v1/sandboxes" and method == "POST":
                assert not self.sid
                self.sid = json.loads(body)["id"]
                assert self.route
            if route.endswith("/endpoints/44772"):
                obj = json.loads(body)
                self.destination = endpoint(obj["endpoint"])
                # Preserve the path. Only the test endpoint's loopback authority changes.
                if self.mode != "direct":
                    obj["endpoint"] = "127.0.0.1:" + str(self.data_port) + self.destination[1]
                    body = json.dumps(obj).encode()
            if route == "/command":
                req = json.loads(b"".join(content) if isinstance(content, list) else content)
                result["op"] = (
                    "exit7"
                    if "printf sample" in req["command"]
                    else ("cwd" if "$PWD" in req["command"] else "setup")
                )
                result["cwd_matches"] = req.get("cwd") == CASE["cwd"]
                lines = body.splitlines(keepends=True)
                events = []
                assert lines
                for line in lines:
                    if not line.strip():
                        continue
                    assert line.startswith(b"{")
                    item = json.loads(line)
                    event = item.get("type")
                    assert (
                        event
                        in {"init", "status", "stdout", "stderr", "ping", "execution_count", "result"} | END
                    )
                    events.append(event)
                result["events"] = events
                result["raw_json"] = True
                result["media_type"] = next(
                    v.split(";")[0] for k, v in reply if k.lower() == "content-type"
                )
                assert result["media_type"] == "text/event-stream"
                if self.mode in ("prefix", "both"):
                    body = b"".join((b"data: " + line) if line.strip() else line for line in lines)
            if route == "/files/download":
                path = parse_qs(loc.query).get("path")
                result["content"] = (
                    "witness"
                    if path == [CASE["witness"]["path"]]
                    else ("binary" if path == [CASE["file"]["path"]] else "other")
                )
                result["size"] = len(body)
        return status, body, reply


def incoming(headers, source):
    limit = 256 * 1024
    encoding = headers.get("Transfer-Encoding", "").lower()
    if not encoding:
        size = int(headers.get("Content-Length", "0"))
        if not 0 <= size <= limit:
            raise ValueError("request length outside fixture limits")
        data = source.read(size)
        if len(data) != size:
            raise ValueError("truncated body")
        return data or None
    if encoding != "chunked" or "Content-Length" in headers:
        raise ValueError("unexpected framing")
    chunks = []
    while len(chunks) < 1024:
        line = source.readline(32)
        if not re.fullmatch(rb"[0-9a-fA-F]+\r\n", line):
            raise ValueError("invalid chunk length")
        size = int(line, 16)
        if not size:
            if source.read(2) != b"\r\n":
                raise ValueError("unexpected trailers")
            return chunks
        if size > limit:
            raise ValueError("request length outside fixture limits")
        data = source.read(size)
        if len(data) != size or source.read(2) != b"\r\n":
            raise ValueError("truncated chunk")
        chunks.append(data)
        limit -= size
    raise ValueError("too many chunks")


@contextlib.contextmanager
def relay(ctx, plane):
    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_call(self):
            try:
                self.connection.settimeout(45)
                headers = {k: v for k, v in self.headers.items() if k.lower() not in IGNORE}
                data = incoming(self.headers, self.rfile)
                code, body, out = ctx.dispatch(plane, self.command, self.path, data, headers)
                self.send_response(code)
                for h, v in out:
                    if h.lower() not in {"server", "date"}:
                        self.send_header(h, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except ProbePending:
                self.close_connection = True
            except Exception as exc:
                ctx.errors.append([plane, type(exc).__name__, line_for(exc)])
                self.send_error(502)

        do_GET = do_POST = do_DELETE = handle_call

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield srv.server_port
        finally:
            srv.shutdown()
            thread.join(5)


def effects_match(row):
    expected = dict(
        commands=[c["expect"] for c in CASE["commands"]],
        bytes_base64=CASE["file"]["bytes_base64"],
        witness=CASE["witness"]["expect"],
    )
    return row["effect"] == expected and row["lifecycle"] == CASE["lifecycle"]


def check_traffic(row):
    traffic = row["exchanges"]

    def count(method, route):
        return sum(
            x["method"] == method and x["route"] == route and 200 <= x.get("status", 0) < 300
            for x in traffic
        )

    if (
        count("POST", "/v1/sandboxes") != 1
        or count("DELETE", "/v1/sandboxes/{id}") != 1
        or not count("GET", "/v1/sandboxes/{id}/endpoints/44772")
    ):
        return False
    if row["mode"] == "direct":
        return not any(x["plane"] == "data" for x in traffic)
    upload = [x for x in traffic if x["route"] == "/files/upload" and x["method"] == "POST"]
    if len(upload) != 1:
        return False
    error = row["effect"].get("upload_error")
    expected = {"witness"} if error else {"binary", "witness"}
    if upload[0]["status"] != (400 if error else 200):
        return False
    if count("GET", "/files/download") != len(expected):
        return False
    if {x.get("content") for x in traffic if x["route"] == "/files/download"} != expected:
        return False
    for op in ["cwd", "exit7"]:
        hits = [x for x in traffic if x.get("op") == op]
        if (
            len(hits) != 1
            or not hits[0]["cwd_matches"]
            or not hits[0]["raw_json"]
            or hits[0]["status"] != 200
        ):
            return False
        if not END.intersection(hits[0]["events"]):
            return False
    return True


def trial(lang, mode, seq):
    ctx = Session()
    ctx.mode = mode
    child = None
    finished = False
    try:
        with relay(ctx, "data") as ctx.data_port, relay(ctx, "lifecycle") as port:
            env = dict(os.environ, CONTROL="127.0.0.1:" + str(port))
            args = ["./go-client"] if lang == "go" else [sys.executable, "consumer.py"]
            child = subprocess.run(args, env=env, capture_output=True, text=True, timeout=125)
            if child.returncode:
                raise RuntimeError("client failed")
            observed = json.loads(child.stdout.strip().splitlines()[-1])
            life = ctx.after()
        # Expose only exercise output and normalized, whitelisted paths/event names.
        assert not ctx.errors
        row = dict(lang=lang, mode=mode, iteration=seq, effect=observed, lifecycle=life, exchanges=ctx.wire)
        assert check_traffic(row)
        row["contract_match"] = effects_match(row)
        # Test each failure independently, then check the unchanged client with both adaptations.
        cmd_ok = lang == "python" or mode in ("prefix", "both")
        file_ok = lang == "python" or mode in ("metadata", "both")
        assert observed["witness"] == CASE["witness"]["expect"]
        assert life == CASE["lifecycle"]
        if cmd_ok:
            assert observed["commands"] == [c["expect"] for c in CASE["commands"]]
        else:
            assert observed["commands"] == [{"error": "missing_terminal"}] * 2
        if file_ok:
            assert (
                observed["bytes_base64"] == CASE["file"]["bytes_base64"] and "upload_error" not in observed
            )
        else:
            assert observed["bytes_base64"] is None and observed["upload_error"] == "HTTP_400"
        assert row["contract_match"] == (cmd_ok and file_ok)
        if row["contract_match"]:
            for fault in ("code", "bytes", "terminal", "cleanup"):
                bad = copy.deepcopy(row)
                if fault == "code":
                    bad["effect"]["commands"][1]["code"] = -1
                if fault == "bytes":
                    bad["effect"]["bytes_base64"] = ""
                if fault == "terminal":
                    for e in bad["exchanges"]:
                        if e.get("op") == "exit7":
                            e["events"] = [t for t in e["events"] if t not in END]
                if fault == "cleanup":
                    bad["lifecycle"]["after"] = 200
                assert not (effects_match(bad) and check_traffic(bad))
        print("PAIR", json.dumps(row, sort_keys=True), flush=True)
        finished = True
    finally:
        if not finished:
            try:
                diag = {
                    "lang": lang,
                    "mode": mode,
                    "wire": ctx.wire,
                    "errors": ctx.errors,
                    "seen": bool(ctx.sid),
                    "pre": ctx.before,
                }
                if child:
                    diag["rc"] = child.returncode
                    diag["stage"] = re.findall(r"^STAGE ([a-z_0-9]+)$", child.stderr, re.M)
                    diag["classes"] = re.findall(
                        r"^(?:[\w.]+\.)?(\w+(?:Error|Exception)): ", child.stderr, re.M
                    )[-3:]
                    diag["source_lines"] = re.findall(
                        r'File ".*?/([\w_-]+\.py)", line (\d+)', child.stderr
                    )[-5:]
                    if child.returncode == 0:
                        obj = json.loads(child.stdout.strip().splitlines()[-1])
                        diag["observed"] = [
                            (
                                c.get("code", "command_error"),
                                len(c.get("stdout", "")),
                                len(c.get("stderr", "")),
                            )
                            for c in obj["commands"]
                        ]
                        diag["witness_ok"] = obj["witness"] == CASE["witness"]["expect"]
                        diag["bytes_ok"] = obj["bytes_base64"] == CASE["file"]["bytes_base64"]
                print("DIAG", json.dumps(diag), flush=True)
            finally:
                if ctx.sid:
                    request(API, "DELETE", ctx.route, headers=AUTH)
                    ctx.after()


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    failures = []
    trials = [
        ("go", "direct"),
        ("go", "raw"),
        ("python", "raw"),
        ("go", "prefix"),
        ("go", "metadata"),
        ("go", "both"),
    ]
    for i in range(3):
        for lang, mode in trials if i % 2 == 0 else reversed(trials):
            try:
                trial(lang, mode, i)
            except Exception as exc:
                print("CHECK", lang, mode, i, type(exc).__name__, line_for(exc), flush=True)
                failures.append((lang, mode))
        if failures:
            break
    assert not failures, failures
    print(
        "Independent Go protocol mismatches reproduced. Python and the combined control matched.",
        flush=True,
    )
