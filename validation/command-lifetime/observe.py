"""Measure command lifetime after callers return, using an independent Docker observer."""

import json
import os
import re
import subprocess
import time

import run as live

COMMAND = "printf '%s\\n' $$ > /tmp/shell-pid; printf start > /tmp/effect; sleep 3; printf late >> /tmp/effect"
HOLD = "; sleep 25; printf final >> /tmp/effect"


class Watch(live.Session):
    def __init__(self):
        super().__init__()
        self.mode = "direct"
        self.samples = []
        self.times = {}
        self.started = None

    def shell(self, script):
        return subprocess.check_output(
            ["docker", "exec", self.container, "sh", "-ec", script],
            text=True,
            timeout=12,
            stderr=subprocess.DEVNULL,
        ).strip()

    def dispatch(self, plane, method, path, content, headers):
        assert plane == "lifecycle"
        if method == "GET" and path == "/_started":
            [self.container] = subprocess.check_output(
                ["docker", "ps", "-q", "--filter", "label=opensandbox.io/id=" + self.sid],
                text=True,
                timeout=10,
            ).splitlines()
            stat = self.shell("""for n in $(seq 1 60); do
  if [ -s /tmp/peer ] && [ -s /tmp/shell-pid ] && [ "$(cat /tmp/effect 2>/dev/null || true)" = start ]; then
    read -r pid </tmp/shell-pid
    awk '{print $1, $22}' /proc/"$pid"/stat
    exit
  fi
  sleep 0.05
done
exit 1""")
            pid, ticks = stat.split()
            assert pid.isdigit() and ticks.isdigit()
            self.identity = (pid, ticks)
            self.started = time.monotonic()
            time.sleep(0.26)
            self.observe()
            assert self.samples[0][1:] == [True, "start"]
            self.times["signal"] = round(time.monotonic() - self.started, 3)
            return 200, b"", []
        if method == "GET" and path == "/_sample":
            self.times["returned"] = round(time.monotonic() - self.started, 3)
            while True:
                self.observe()
                if self.samples[-1][0] > self.limit + 1.2:
                    break
                time.sleep(0.22 if self.samples[-1][0] < 9 or self.samples[-1][0] > 55 else 1.5)
            return 200, b"", []
        return super().dispatch(plane, method, path, content, headers)

    def observe(self):
        pid, ticks = self.identity
        result = self.shell(f"""printf '%s ' "$(cat /tmp/effect)"
if test -r /proc/{pid}/stat; then
  awk '{{print $22, $3}}' /proc/{pid}/stat 2>/dev/null || true
fi""").split()
        assert result[0] in ("start", "startlate", "startlatefinal")
        alive = len(result) == 3 and result[1] == ticks and result[2] not in ("Z", "X")
        self.samples.append([round(time.monotonic() - self.started, 3), alive, result[0]])


def exercise(mode, seq, ttl=8):
    ctx = Watch()
    ctx.limit = ttl
    complete = False
    child = None
    try:
        with live.relay(ctx, "lifecycle") as port:
            env = dict(
                os.environ,
                CONTROL=f"127.0.0.1:{port}",
                MODE=mode,
                TTL=str(ttl),
                SCRIPT=COMMAND + ("" if mode == "normal" else HOLD.replace("sleep 25", "sleep 80")),
            )
            args = ["./go-base" if mode == "base" else "./go-fix"]
            child = subprocess.run(args, env=env, capture_output=True, text=True, timeout=115)
        assert not ctx.errors and child.returncode == 0
        result = json.loads(child.stdout.strip().splitlines()[-1])
        life = ctx.after()
        assert life == {"before": 200, "after": 404, "remaining_containers": 0}
        assert result["cancelled"] == (mode != "normal") and result["follow_up"]
        assert result["effect"] == ctx.samples[-1][2]
        assert len([r for r in ctx.wire if r["method"] == "POST" and r["status"] == 202]) == 1
        assert len([r for r in ctx.wire if r["method"] == "DELETE" and r["status"] == 204]) == 1
        assert result["parallel"]
        assert result["init_ms"] < result["signal_ms"]
        assert result["interrupts"] == result["confirmed"] == int(mode == "fixed")
        assert result["effect"] == ("start" if mode == "fixed" else "startlate")
        if mode == "fixed":
            assert all(not live_ for t, live_, _ in ctx.samples if t > 3.5)
        if mode == "base":
            assert any(t > ttl - 1.5 and live_ for t, live_, _ in ctx.samples)
        if mode == "normal":
            assert result["effect"] == "startlate"
        else:
            assert result["signal_ms"] < 2600
        assert not ctx.samples[-1][1]
        print(
            "CANCEL",
            json.dumps(
                dict(
                    mode=mode,
                    ttl_s=ttl,
                    seq=seq,
                    client=result,
                    life=life,
                    events=ctx.times,
                    samples=ctx.samples,
                )
            ),
            flush=True,
        )
        complete = True
    finally:
        if not complete:
            stage = re.findall(r"^STAGE ([a-z_0-9]+)$", child.stderr, re.M) if child else []
            print("CHECK", mode, seq, stage, ctx.errors, ctx.times, ctx.samples[-2:], flush=True)
            if ctx.sid:
                live.request(live.API, "DELETE", ctx.route, headers=live.AUTH)
                ctx.after()


if __name__ == "__main__":
    assert os.environ["GITHUB_REPOSITORY"] == "lilong555/fast-sandbox"
    exercise("normal", 0)
    for i in range(3):
        for arm in ["base", "fixed"] if i % 2 == 0 else ["fixed", "base"]:
            exercise(arm, i)
    exercise("base", 3, 60)
    exercise("fixed", 3, 60)
