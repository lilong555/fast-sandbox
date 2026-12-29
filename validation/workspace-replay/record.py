"""Collect a small whitelist of fields from the self-hosted reference provider."""
import json
from pathlib import Path
import os
from urllib.parse import parse_qs, urlsplit

import run as live
from protocol import command, upload

case = live.CASE


def sample(body, name):
    rows = []
    events = []
    for line in body.splitlines(keepends=True):
        row = line.rstrip(b"\r\n")
        if not row:
            rows.append(line.decode("ascii"))
            continue
        assert row.startswith(b"{")
        event = json.loads(row)
        kind = event["type"]
        events.append(kind)
        assert isinstance(event["timestamp"], int)
        node = {"type": kind, "timestamp": 1700000000000 + len(events)}
        if kind == "init":
            assert event["text"]
            node["text"] = "fixture-command-" + str(name)
        elif kind in ("stdout", "stderr"):
            assert event["text"] in ["/tmp", "sample", "note"]
            node["text"] = event["text"]
        elif kind == "error":
            error = event["error"]
            assert error["ename"] == "CommandExecError" and error["evalue"] == "7"
            node["error"] = {"ename": error["ename"], "evalue": error["evalue"]}
            if "exit_code" in error:
                assert error["exit_code"] == 7
                node["error"]["exit_code"] = error["exit_code"]
        else:
            assert kind in ("execution_complete", "ping")
        if "exit_code" in event:
            assert event["exit_code"] in (0, 7, None)
            node["exit_code"] = event["exit_code"]
        rows.append(json.dumps(node, separators=(",", ":")) + line[len(row):].decode("ascii"))
    assert events and events[-1] in {"execution_complete", "error"}
    return "".join(rows)


class Reference(live.Session):
    def __init__(self):
        super().__init__()
        self.frames = {}
        self.upload_request = None
        self.reads = {}

    def dispatch(self, plane, method, path, content, headers):
        raw = b"".join(content) if isinstance(content, list) else content
        route = urlsplit(path).path
        if plane == "data" and route.endswith("/command"):
            key = command(case, raw)
            assert key not in self.frames
        if plane == "data" and route.endswith("/files/upload"):
            kind = next(v for k,v in headers.items() if k.lower() == "content-type")
            assert self.upload_request is None
            self.upload_request = upload(case, kind, raw)
        status, body, out = super().dispatch(plane, method, path, content, headers)
        if plane == "data" and route.endswith("/command"):
            assert status == 200
            self.frames[key] = sample(body, len(self.frames) + 1)
        if plane == "data" and route.endswith("/files/download"):
            loc = parse_qs(urlsplit(path).query)["path"]
            assert loc in ([case["file"]["path"]], [case["witness"]["path"]]) and status == 200
            self.reads[loc[0]] = len(body)
        return status, body, out

    def after(self):
        life = super().after()
        if not self.errors and len(self.frames) >= 2 and self.upload_request:
            assert self.reads == {case["file"]["path"]: 9, case["witness"]["path"]: 2}
            assert life == case["lifecycle"]
            obj = {"commands": self.frames, "upload": self.upload_request, "reads": self.reads}
            assert len(json.dumps(obj)) < 4800
            print("NORMALIZED", json.dumps(obj, sort_keys=True), flush=True)
        return life


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    live.Session = Reference
    for client in ("go", "python"):
        live.trial(client, "raw", 0)
