"""Configure one pinned two-slot Fastlet for ordinary guest shutdown checks."""
from pathlib import Path
import subprocess as sp


def replace(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new)


script = Path("run.py")
s = script.read_text()
s = s[:s.index("def client_call(label):")] + Path("../e7-lifetime/test.part").read_text() + "\n\n" + s[s.index("def stop(proc):"):]
s = replace(s, 'print("T6",json.dumps', 'print("LIFETIME",json.dumps')
s = replace(s, "            gate(self.command, r.status, obj, data)", """            if self.command == "GET":
                note_get(self.path, start, time.monotonic(), r.status, obj)
            gate(self.command, r.status, obj, data)""")
s = replace(s, "        cr_uids[name] = uid", """        track(action, name, uid, runtime, ready, deleting)
        cr_uids[name] = uid""")
s = replace(s, '        client_call(None)\n', '')
s = s[:s.index('        if gate_choice == "cached":')] + '''        assert gate_choice == "cached"
        confirm_via_api()
        wait_for_image(monitor, status_history)
        assert image_ready(pool_signal(tid)) and cached()
        try:
            measure(watcher, cached)
        finally:
            for item in set(allocations):
                if call("GET", "sandboxes/" + item)[0] != 404:
                    emit("fallback", status=call("DELETE", "sandboxes/" + item)[0])


''' + s[s.index('if __name__ == "__main__":'):]
s = replace(s, '        probe()\n', '''        try:
            probe()
        except Exception as exc:
            import traceback
            emit("failed", error=type(exc).__name__,
                 frames=[(i.name, i.lineno) for i in traceback.extract_tb(exc.__traceback__)])
            sys.exit(1)
''')
compile(s, "run.py", "exec")
script.write_text(s)
boot = Path("boots.sh")
text = replace(boot.read_text(), "MAX_SANDBOXES_PER_POD=1 WARM_IMAGES=1",
               "MAX_SANDBOXES_PER_POD=2 WARM_IMAGES=1")
sp.run(["bash", "-n"], input=text, text=True, check=True)
boot.write_text(text)
