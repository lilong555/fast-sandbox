"""Read a single-Fastlet SandboxPool until the selected native template is cached."""

import argparse
import json
import math
import subprocess
import sys
import time


def available(pool, image):
    meta = pool["metadata"]
    generation = meta.get("generation")
    status = pool.get("status") or {}
    if not generation or meta.get("deletionTimestamp") or status.get("readyPods") != 1:
        return False
    if image not in (pool["spec"].get("warmImages") or []):
        return False
    for kind in ("RuntimeReady", "InfraReady"):
        matches = [row for row in status.get("conditions", []) if row.get("type") == kind]
        if (
            len(matches) != 1
            or matches[0].get("status") != "True"
            or matches[0].get("observedGeneration") != generation
        ):
            return False
    rows = [row for row in status.get("warmImages", []) if row.get("image") == image]
    if len(rows) != 1:
        return False
    row = rows[0]
    return (
        row.get("observedGeneration") == generation
        and row.get("desiredFastlets") == row.get("cachedFastlets") == 1
        and row.get("failedFastlets", 0) == row.get("pullingFastlets", 0) == 0
    )


def wait(read, image, seconds, clock=time.monotonic, pause=time.sleep):
    start = clock()
    deadline = start + seconds
    identity = None
    observations = 0
    while clock() < deadline:
        remaining = deadline - clock()
        if remaining <= 0:
            break
        pool = read(remaining)
        observations += 1
        meta = pool["metadata"]
        if meta.get("deletionTimestamp") or not meta.get("uid"):
            raise ValueError("Pool is terminating or has no UID.")
        if identity is None:
            identity = meta["uid"]
        if identity != meta["uid"]:
            raise ValueError("The pool was replaced during observation.")
        if image not in (pool["spec"].get("warmImages") or []):
            raise ValueError("The pool does not request this template in spec.warmImages.")
        if available(pool, image):
            elapsed = clock() - start
            if elapsed > seconds:
                break
            return {"cached": True, "elapsed_s": round(elapsed, 3), "samples": observations}
        pause(min(1.0, max(0, deadline - clock())))
    raise TimeoutError("No current cache confirmation within the requested time.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("namespace")
    parser.add_argument("pool")
    parser.add_argument("template", help="Exact native template ID listed in spec.warmImages.")
    parser.add_argument("--timeout", type=float, default=300, help="Total wait in seconds.")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("The timeout must be finite and positive.")

    def read(remaining):
        cmd = [
            "kubectl",
            "--namespace=" + args.namespace,
            "--request-timeout=10s",
            "get",
            "sandboxpools.sandbox.fast.io/" + args.pool,
            "-o",
            "json",
        ]
        return json.loads(subprocess.check_output(cmd, timeout=min(remaining, 12)))

    try:
        print(json.dumps(wait(read, args.template, args.timeout)))
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
