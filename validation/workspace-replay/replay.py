"""Replay normalized execd responses to real clients without running any commands."""

import base64
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

from protocol import command, upload
from transport import relay

FIXTURE = json.loads(Path("fixture.json").read_text())
FIRST, SECOND = FIXTURE["commands"]
PARENT = "/v1/sandboxes/fixture"
JSON = [("Content-Type", "application/json")]
BINARY = [("Content-Type", "application/octet-stream")]


class Session:
    def __init__(self, order, truncate):
        self.errors = []
        self.events = Counter()
        self.blob = None
        self.order = order
        self.truncate = truncate

    def dispatch(self, plane, method, path, content, headers):
        parsed = urlsplit(path)
        assert not (parsed.scheme or parsed.netloc)
        route = parsed.path
        data = b"".join(content) if isinstance(content, list) else content
        verb = (method, route)
        fields = {k.lower(): v for k, v in headers.items()}
        if plane == "control":
            assert fields["open-sandbox-api-key"] == "test-only"
            for port in ("44772", "18080"):
                if verb == ("GET", PARENT + "/endpoints/" + port):
                    self.events[port] += 1
                    return (
                        200,
                        json.dumps({"endpoint": "127.0.0.1:" + str(self.execd)}).encode(),
                        JSON,
                    )
            assert verb == ("DELETE", PARENT)
            self.events["deleted"] += 1
            return 204, b"", []
        assert plane == "data" and self.events["44772"] >= 1 and not self.events["deleted"]
        if verb == ("GET", "/ping"):
            self.events["ping"] += 1
            return 200, b"pong", []
        if verb == ("POST", "/command"):
            key = command(FIXTURE, data)
            if key == "prepare":
                self.events["prepare"] += 1
                body = FIXTURE["prepare"]
            else:
                index = [FIRST["input"], SECOND["input"]].index(key)
                self.events["cmd" + str(index)] += 1
                item = FIXTURE["commands"][index]
                body = item["responses"][self.order if index == 1 else 0]
                if self.truncate == index:
                    rows = body.splitlines(keepends=True)
                    assert json.loads(rows[-2])["type"] in ("error", "execution_complete")
                    body = "".join(rows[:-2])
                    self.events["truncated"] += 1
            return 200, body.encode(), [("Content-Type", FIXTURE["media_type"])]
        if verb == ("POST", "/files/upload"):
            self.events["upload"] += 1
            try:
                parts = upload(FIXTURE, fields["content-type"], data)
            except ValueError as exc:
                if str(exc) != "metadata is a plain form field":
                    raise
                self.events["rejected_field"] += 1
                return 400, b'{"message":"metadata file is missing"}', JSON
            assert parts == FIXTURE["file"]["parts"]
            self.blob = base64.b64decode(parts["file"]["bytes_base64"], validate=True)
            return 200, b"{}", JSON
        assert verb == ("GET", "/files/download")
        assert parse_qs(parsed.query)["path"] == [FIXTURE["file"]["path"]]
        self.events["download"] += 1
        assert self.blob
        return 200, self.blob, BINARY


def exercise(client, order, truncate=None):
    session = Session(order, truncate)
    with relay(session, "data") as session.execd, relay(session, "control") as control:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
        }
        env.update(
            CONTROL=f"127.0.0.1:{control}",
            NO_PROXY="127.0.0.1,localhost",
            no_proxy="127.0.0.1,localhost",
        )
        cmd = (
            [sys.executable, "consumer.py"] if client == "python" else [str(Path(client).resolve())]
        )
        child = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45)
    assert not session.errors, session.errors
    if child.returncode:
        raise RuntimeError((client, order, truncate, child.returncode, dict(session.events)))
    seen = session.events
    got = json.loads(child.stdout.strip().splitlines()[-1])
    assert all(seen[k] == 1 for k in ("cmd0", "cmd1", "upload", "deleted"))
    assert seen["44772"] >= 1
    assert seen["truncated"] == int(truncate is not None)
    if client == "go-main":
        assert seen["rejected_field"] == 1 and not seen["download"]
        assert (
            got["commands"] == [dict(error="missing_terminal")] * 2
            and got["upload_error"] == "HTTP_400"
        )
    else:
        assert seen["download"] == 1 and not seen["rejected_field"]
        assert got["bytes_base64"] == FIXTURE["file"]["bytes_base64"]
        for n, item in enumerate(FIXTURE["commands"]):
            want = dict(error="missing_terminal") if truncate == n else item["expect"]
            if got["commands"][n] != want:
                raise AssertionError((client, n, truncate, got["commands"][n].get("code")))
    print(
        "REPLAY",
        json.dumps(
            dict(client=client, order=order, removed_terminal=truncate, observed=got, calls=seen),
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    assert __debug__
    selected = sys.argv[1:] or ["go-main", "go-pr", "python"]
    assert all(k in ("go-main", "go-pr", "python") for k in selected)
    for language in selected:
        for order in range(2):
            exercise(language, order)
        if language != "go-main":
            exercise(language, 0, 0)
            exercise(language, 1, 1)
