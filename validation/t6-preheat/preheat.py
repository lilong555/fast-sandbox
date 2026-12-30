"""Measure the first call at pool readiness or after template-specific cache confirmation."""

from pathlib import Path
import subprocess as sp


def amend(src, key, value):
    assert src.count(key) == 1, key
    return src.replace(key, value)


def stage(name, source):
    Path(name).write_text(source)
    if name.endswith(".py"):
        compile(source, name, "exec")
    else:
        sp.run(["bash", "-n"], input=source, text=True, check=True)


def source(name):
    return Path(name).read_text()


mode = source("boots.sh")
mode = amend(mode, "WARM_IMAGES=0", "WARM_IMAGES=1")
mode = amend(
    mode,
    "python3 native_build.py",
    """echo "94c91f589ea6d12779f91b76cfecb1e09ea9280ce17c775f8447c29289b16fcf  $START" | sha256sum -c -
python3 native_build.py""",
)
stage("boots.sh", mode)
builder = source("native_build.py")
# The pinned lab builds the native template through the API, without installing the CLI.
builder = amend(
    builder,
    '"$CASE_DIR/run.py" build',
    '''"$CASE_DIR/run.py" build
    TEMPLATE_ID="$(cat "$W/template-id")"
    test -n "$TEMPLATE_ID"
    date +%s%N > "$W/template-ready-ns"''',
)
builder = amend(
    builder,
    "start.write_text(source)",
    """section(
    '\\tif [[ "$WARM_IMAGES" == "1" ]]; then',
    '\\n}',
    '\\tdate +%s%N > "$W/pool-ready-ns"'
)
start.write_text(source)""",
)
stage("native_build.py", builder)
s = source("run.py")
s = amend(s, "def probe():", source("../t6-preheat/observe.part") + "\n\ndef probe():")
s = amend(
    s,
    "        counters=dict(",
    """        transferred={k:int(float(v)) for k,v in re.findall(
            r'^dart_bytes_total\\{direction="(origin_in|peer_in|client)"\\}\\s+(\\S+)', out, re.M)},
        counters=dict(""",
)
s = amend(
    s,
    '        assert not cached(), "template already cached"',
    """        gate_choice = os.environ["TRAFFIC_START"]
        assert gate_choice in ("pool","cached")
        assert variant in ("default","timed30")
        pool_at = int((W/"pool-ready-ns").read_text())
        template_at = int((W/"template-ready-ns").read_text())
        emit("gate", choice=gate_choice, pool_ready_ns=pool_at, template_ready_ns=template_at)
        first = pool_signal(tid)
        assert first["infra"] == first["runtime"] == "True" and first["ready"] == 1
        status_history = []
        done = threading.Event()
        monitor = threading.Thread(target=observe_preheat, args=(tid,manifest,done,status_history),daemon=True)
        monitor.start()
        stack.callback(monitor.join,18)
        stack.callback(done.set)""",
)
begin = s.index('        phase = "cold"')
end = s.index('        emit(\\n            "cache_state",'.replace("\\n", "\n"), begin)
s = (
    s[:begin]
    + """        def confirm_via_api():
            report = json.loads(sp.check_output(
                [sys.executable,"../t6-preheat/wait_template.py",NS,"firecracker-egress-pool",tid],
                text=True,timeout=320))
            assert report["cached"]
            emit("api_cache_gate", **report)
        if gate_choice == "cached":
            confirm_via_api()
        phase="first"
        dart()
        signal = pool_signal(tid)
        present = cached()
        if gate_choice=="cached":
            assert image_ready(signal) and present
        emit("first_call", cached=present, signal=signal, since_pool_ready=(time.time_ns()-pool_at)/1e9)
        phase="warm-initial" if present else "cold"
        first_ok = trial()
        dart()
        emit("after_attempt", result=first_ok, cached=cached())
        if gate_choice == "pool":
            confirm_via_api()
        wait_for_image(monitor,status_history)
        assert image_ready(pool_signal(tid)) and cached()
"""
    + s[end:]
)
s = amend(s, "cold=cold, warm=passes", "first=first_ok, warm=passes")
s = amend(s, "        if cold:", "        if first_ok:")
s = amend(
    s,
    '        emit("checked", creates=len(rows), unique=len(previous_crs))',
    """        assert image_ready(pool_signal(tid))
        assert not json.loads(kube("get", "sandboxes.sandbox.fast.io", "-o", "json"))["items"]
        if gate_choice=="cached":
            assert first_ok
        emit("checked", creates=len(rows), unique=len(previous_crs), no_resources=True)""",
)
stage("run.py", s)
