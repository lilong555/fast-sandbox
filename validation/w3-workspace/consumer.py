"""Use the Python workspace and let write_file issue its own mkdir."""

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path

from agentscope.workspace import OpenSandboxBackend
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig


async def run():
    fixture = json.loads(Path("case.json").read_text())
    cfg = ConnectionConfig(
        api_key="test-only", domain=os.environ["CONTROL"], protocol="http", disable_metrics=True
    )
    sb = await Sandbox.connect("fixture", connection_config=cfg)
    results = {}
    try:
        backend = OpenSandboxBackend(sb, workdir=fixture["cwd"])
        for key in fixture["sequences"]["with_parent"]:
            item = fixture["operations"][key]
            if item.get("via") == "upload":
                continue
            if item["op"] == "exec":
                out = await backend.exec_shell(["sh", "-c", item["script"]], timeout=15)
                if out.exit_code == -1 and b"without a terminal event" in out.stderr:
                    results[key] = {"error": "missing_terminal"}
                    return results
                results[key] = dict(
                    exit=out.exit_code, stdout=out.stdout.decode(), stderr=out.stderr.decode()
                )
            elif item["op"] == "upload":
                data = base64.b64decode(item["bytes_base64"], validate=True)
                await backend.write_file(item["path"], data)
            elif item["op"] == "download":
                data = await backend.read_file(item["path"])
                results[key] = {"sha256": hashlib.sha256(data).hexdigest()}
            elif item["op"] == "delete":
                return results
            else:
                raise ValueError(key)
        raise ValueError("sequence missing delete")
    finally:
        try:
            await sb.kill()
        finally:
            await sb.close()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run())))
