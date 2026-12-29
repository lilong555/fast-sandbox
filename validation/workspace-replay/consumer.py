"""Read a shared transcript with the real Python workspace backend."""

import asyncio
import base64
import json
import os
from pathlib import Path

from agentscope.workspace import OpenSandboxBackend
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig


async def run():
    case = json.loads(Path("fixture.json").read_text())
    cfg = ConnectionConfig(
        api_key="test-only", domain=os.environ["CONTROL"], protocol="http", disable_metrics=True
    )
    sb = await Sandbox.connect("fixture", connection_config=cfg)
    try:
        backend = OpenSandboxBackend(sb, workdir=case["cwd"])
        rows = []
        for item in case["commands"]:
            output = await backend.exec_shell(["sh", "-c", item["input"]], timeout=15)
            if output.exit_code == -1 and b"without a terminal event" in output.stderr:
                rows.append({"error": "missing_terminal"})
            else:
                rows.append(
                    dict(
                        code=output.exit_code,
                        stdout=output.stdout.decode(),
                        stderr=output.stderr.decode(),
                    )
                )
        f = case["file"]
        await backend.write_file(f["path"], base64.b64decode(f["bytes_base64"], validate=True))
        body = await backend.read_file(f["path"])
        print(json.dumps(dict(commands=rows, bytes_base64=base64.b64encode(body).decode())))
    finally:
        try:
            await sb.kill()
        finally:
            await sb.close()


if __name__ == "__main__":
    asyncio.run(run())
