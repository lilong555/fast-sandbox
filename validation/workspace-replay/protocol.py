"""Wire properties shared by the live collector and the offline replay."""
import base64
import json
import shlex
from email import policy
from email.parser import BytesParser


def command(case, raw):
    req = json.loads(raw)
    assert req.get("cwd") == case["cwd"] and not req.get("background")
    script = req["command"]
    argv = shlex.split(script)
    if argv == ["mkdir", "-p", case["cwd"]]:
        return "prepare"
    for item in case["commands"]:
        if script == item["input"] or argv == ["sh", "-c", item["input"]]:
            return item["input"]
    raise AssertionError("command does not match the fixture")


def upload(case, kind, raw):
    assert kind.startswith("multipart/form-data;")
    msg = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + kind + "\r\n\r\n").encode("ascii") + raw
    )
    assert msg.is_multipart() and not msg.defects
    parts = list(msg.iter_parts())
    assert len(parts) == 2
    files = {part.get_param("name", header="Content-Disposition"): part for part in parts}
    assert set(files) == {"metadata", "file"}
    assert all(f.get_content_disposition() == "form-data" for f in files.values())
    meta, data = files["metadata"], files["file"]
    if not meta.get_filename():
        raise ValueError("metadata is a plain form field")
    assert meta.get_content_type() == "application/json" and data.get_filename()
    decoded = json.loads(meta.get_payload(decode=True))
    assert decoded["path"] == case["file"]["path"] and decoded["mode"] == 644
    expected = base64.b64decode(case["file"]["bytes_base64"], validate=True)
    assert data.get_payload(decode=True) == expected
    return {
        "metadata": {"filename": True, "media_type": "application/json", "path": decoded["path"], "mode": 644},
        "file": {"filename": True, "bytes_base64": base64.b64encode(expected).decode()},
    }
