"""Run the AgentScope Python backend with an explicitly owned OpenSandbox."""

import asyncio
import base64
import json
import os
from datetime import timedelta
from pathlib import Path
import urllib.request

from agentscope.workspace import OpenSandboxBackend
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig


async def exercise():
    spec = json.loads(Path("case.json").read_text())
    host = os.environ["CONTROL"]
    config = ConnectionConfig(
        api_key=os.environ["CASE_KEY"], domain=host, protocol="http", disable_metrics=True
    )
    sandbox = await Sandbox.create(
        image=os.environ["IMAGE"],
        timeout=timedelta(minutes=5),
        resource={"cpu": "500m", "memory": "512Mi"},
        entrypoint=["tail", "-f", "/dev/null"],
        connection_config=config,
    )
    try:
        with urllib.request.urlopen("http://" + host + "/_ready", timeout=35) as response:
            assert response.status == 200
        backend = OpenSandboxBackend(sandbox, workdir=spec["cwd"])
        cmds = []
        for c in spec["commands"]:
            r = await backend.exec_shell(["sh", "-c", c["input"]], timeout=15)
            cmds.append(dict(code=r.exit_code, stdout=r.stdout.decode(), stderr=r.stderr.decode()))
        witness = (await backend.read_file(spec["witness"]["path"])).decode()
        path = spec["file"]["path"]
        await backend.write_file(path, base64.b64decode(spec["file"]["bytes_base64"], validate=True))
        data = await backend.read_file(path)
        print(
            json.dumps(dict(commands=cmds, witness=witness, bytes_base64=base64.b64encode(data).decode()))
        )
    finally:
        try:
            await sandbox.kill()
        finally:
            await sandbox.close()


if __name__ == "__main__":
    asyncio.run(exercise())
