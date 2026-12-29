"""Cancel the stock Python workspace only after the shell has written its marker."""

import asyncio
from datetime import timedelta
import json
import os
import time
from urllib.request import urlopen

from agentscope.workspace import OpenSandboxBackend
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig


def observe(event):
    with urlopen("http://" + os.environ["CONTROL"] + "/" + event, timeout=35) as r:
        assert r.status == 200


async def run():
    cfg = ConnectionConfig(
        api_key=os.environ["CASE_KEY"],
        domain=os.environ["CONTROL"],
        protocol="http",
        disable_metrics=True,
    )
    sb = await Sandbox.create(
        image=os.environ["IMAGE"],
        timeout=timedelta(minutes=5),
        resource={"cpu": "500m", "memory": "512Mi"},
        entrypoint=["tail", "-f", "/dev/null"],
        connection_config=cfg,
    )
    try:
        await asyncio.to_thread(observe, "_ready")
        backend = OpenSandboxBackend(sb, workdir="/tmp")
        start = time.monotonic()
        task = asyncio.create_task(
            backend.exec_shell(["sh", "-c", os.environ["SCRIPT"]], timeout=8)
        )
        await asyncio.to_thread(observe, "_started")
        requested = time.monotonic()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            done = time.monotonic()
        else:
            raise RuntimeError("unexpected completion")
        await asyncio.to_thread(observe, "_sample")
        data = await backend.read_file("/tmp/effect")
        result = await backend.exec_shell(["printf", "ready"], timeout=8)
        assert result.exit_code == 0 and result.stdout == b"ready"
        print(
            json.dumps(
                dict(
                    cancelled=True,
                    signal_ms=round((requested - start) * 1000),
                    return_ms=round((done - requested) * 1000),
                    effect=data.decode(),
                    follow_up=True,
                )
            )
        )
    finally:
        try:
            await sb.kill()
        finally:
            await sb.close()


if __name__ == "__main__":
    asyncio.run(run())
