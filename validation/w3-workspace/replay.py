"""Replay one recorded workspace case on loopback. Never execute the scripts here."""

import base64
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit

from transport import relay

if not __debug__:
    raise RuntimeError("enable Python assertions")

CASE = json.loads(Path("case.json").read_text())
assert CASE["version"] == 1 and CASE["order"] == "exact_per_stream"
assert CASE["responses"] == "responses.json"
OPS = CASE["operations"]
WIRE = json.loads(Path(CASE["responses"]).read_text())
PARENT = "/v1/sandboxes/fixture"
JSON = [("Content-Type", "application/json")]
BINARY = [("Content-Type", "application/octet-stream")]
PROFILES = {"go": "direct", "python": "with_parent"}


def check_stream(raw, expected):
    events = [json.loads(line) for line in raw.splitlines() if line]
    assert sum(e["type"] in ("error", "execution_complete") for e in events) == 1
    terminal = events[-1]
    if terminal["type"] == "error":
        detail = terminal["error"]
        assert detail["ename"] == "CommandExecError" and detail["exit_code"] != 0
        code = detail["exit_code"]
    else:
        assert terminal["type"] == "execution_complete"
        code = terminal["exit_code"]
    assert type(code) is type(expected["exit"]) is int and code == expected["exit"]
    for channel in ("stdout", "stderr"):
        text = "".join(e["text"] for e in events if e["type"] == channel)
        assert text == expected[channel]


def check_bytes(data, op):
    assert hashlib.sha256(data).hexdigest() == op["expect"]["sha256"]


def upload(kind, raw, op):
    assert kind.startswith("multipart/form-data;")
    msg = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + kind + "\r\n\r\n").encode("ascii") + raw
    )
    parts = list(msg.iter_parts())
    assert not msg.defects and len(parts) == 2
    files = {p.get_param("name", header="Content-Disposition"): p for p in parts}
    assert set(files) == {"metadata", "file"}
    assert all(p.get_content_disposition() == "form-data" and p.get_filename() for p in parts)
    assert files["metadata"].get_content_type() == "application/json"
    metadata = json.loads(files["metadata"].get_payload(decode=True))
    assert metadata["path"] == op["path"] and metadata["mode"] == op["mode"]
    blob = files["file"].get_payload(decode=True)
    assert blob == base64.b64decode(op["bytes_base64"], validate=True)
    check_bytes(blob, op)
    return blob


class Session:
    def __init__(self, profile, variant):
        self.sequence = CASE["sequences"][profile]
        self.variant = variant
        self.drop = variant.get("drop_terminal")
        if self.drop:
            assert variant["expect_error"] == "missing_terminal"
            self.sequence = self.sequence[: self.sequence.index(self.drop) + 1] + ["delete"]
        self.errors = []
        self.seen = []
        self.discovered = False
        self.blob = None
        self.lock = threading.Lock()

    def dispatch(self, plane, method, path, content, headers):
        with self.lock:
            assert len(self.seen) < len(self.sequence)
            parsed = urlsplit(path)
            assert not (parsed.scheme or parsed.netloc)
            route = parsed.path
            fields = {k.lower(): v for k, v in headers.items()}
            if plane == "control":
                assert fields["open-sandbox-api-key"] == "test-only"
                if method == "GET":
                    assert route in (PARENT + "/endpoints/44772", PARENT + "/endpoints/18080")
                    if route.endswith("/44772"):
                        self.discovered = True
                    return 200, json.dumps({"endpoint": f"127.0.0.1:{self.execd}"}).encode(), JSON
            else:
                assert plane == "data" and self.discovered
                if (method, route) == ("GET", "/ping"):
                    return 200, b"pong", []
            key = self.sequence[len(self.seen)]
            data = b"".join(content) if isinstance(content, list) else content
            result = self.exchange(key, plane, method, parsed, data, fields)
            self.seen.append(key)
            return result

    def exchange(self, key, plane, method, parsed, data, fields):
        op = OPS[key]
        verb = method, parsed.path
        if op["op"] == "delete":
            assert plane == "control" and verb == ("DELETE", PARENT)
            assert op["expect"] == {"status": 204}
            return 204, b"", []
        assert plane == "data"
        if op["op"] == "exec":
            assert verb == ("POST", "/command")
            req = json.loads(data)
            assert req.get("cwd") == CASE["cwd"] and not req.get("background")
            script = req["command"]
            if key == "mkdir":
                assert shlex.split(script) == ["mkdir", "-p", CASE["cwd"]]
                assert script == op["script"]
            else:
                assert script == op["script"] or shlex.split(script) == ["sh", "-c", op["script"]]
            raw = WIRE[key]
            if key == "exec7":
                raw = raw[self.variant[key]]
            check_stream(raw, op["expect"])
            if key == self.drop:
                lines = raw.splitlines(keepends=True)
                assert not lines[-1].strip() and json.loads(lines[-2])["type"] in (
                    "execution_complete",
                    "error",
                )
                raw = "".join(lines[:-2])
            return 200, raw.encode(), [("Content-Type", WIRE["media_type"])]
        if op["op"] == "upload":
            assert verb == ("POST", "/files/upload")
            self.blob = upload(fields["content-type"], data, op)
            return 200, b"{}", JSON
        assert op["op"] == "download" and verb == ("GET", "/files/download")
        assert parse_qs(parsed.query, keep_blank_values=True)["path"] == [op["path"]]
        if key == "witness":
            blob = base64.b64decode(WIRE["witness_base64"], validate=True)
        else:
            assert self.blob is not None
            blob = self.blob
        check_bytes(blob, op)
        return 200, blob, BINARY

    def verify(self, results):
        assert not self.errors and self.seen == self.sequence
        expected = {}
        for key in self.sequence:
            op = OPS[key]
            if key == self.drop:
                expected[key] = {"error": self.variant["expect_error"]}
            elif op["op"] in ("exec", "download") and not op.get("via"):
                expected[key] = op["expect"]
        assert json.dumps(results, sort_keys=True) == json.dumps(expected, sort_keys=True), results


def exercise(client, variant):
    session = Session(PROFILES[client], variant)
    with relay(session, "data") as session.execd, relay(session, "control") as control:
        env = dict(
            CONTROL=f"127.0.0.1:{control}",
            HOME=os.environ["HOME"],
            PATH="/usr/bin:/bin",
            NO_PROXY="127.0.0.1,localhost",
        )
        cmd = (
            [sys.executable, "-B", "consumer.py"]
            if client == "python"
            else [str(Path(os.environ.get("GO_CONSUMER", "go-pr")).resolve())]
        )
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45)
    assert not session.errors, session.errors
    if result.returncode:
        raise RuntimeError((client, result.returncode, session.seen, result.stderr[-400:]))
    answers = json.loads(result.stdout.strip().splitlines()[-1])
    session.verify(answers)
    print(
        "REPLAY",
        json.dumps(
            dict(client=client, case=variant, operations=session.seen, results=answers),
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    for name in sys.argv[1:] or PROFILES:
        for test in CASE["cases"]:
            exercise(name, test)
