"""Prepare the pinned private KVM entrypoint for the warm E7 workload."""
from pathlib import Path
import subprocess as sp
import os

run=Path("run.py").read_text()
part=Path("../e7-workload/test.part").read_text()
a=run.index("EXPIRIES =")
b=run.index("def stop(proc):",a)
run=run[:a]+part+"\n\n"+run[b:]
a=run.index('        assert not cached(),')
b=run.index('if __name__ == "__main__":',a)
run=run[:a]+'''        try:
            exercise(watcher,cached)
        finally:
            for v in list(ACTIVE.values()):
                try:
                    close(v)
                except Exception as exc:
                    emit("fallback",error=type(exc).__name__)
            for sid in set(allocations)-OBSERVED:
                if not gone(sid):
                    emit("native_fallback",status=call("DELETE","sandboxes/"+sid)[0])


'''+run[b:]
run=run.replace("gate(self.command, r.status, obj, data)",'gate(self.command, r.status, obj, self.path, start)')
run=run.replace('"T6"','"E7"').replace('mode="timed" if timed else "split"','mode="loopback"')
run=run.replace('if event not in ("native","cr")','if event not in ("native","cr","native_error")')
run=run.replace('"4Gi"', '"2Gi"')
assert 'gate(self.command, r.status, obj, self.path, start)' in run
run=run.replace("        cr_uids[name] = uid","        track_cr(action, name, uid, ready, deleting)"+chr(10)+"        cr_uids[name] = uid")
assert run.count("track_cr(")==2
compile(run,"run.py","exec")
Path("run.py").write_text(run)
boot=Path("boots.sh").read_text()
assert boot.count("MAX_SANDBOXES_PER_POD=1 ")==1
size=int(os.environ["E7_SLOTS"])
assert size in (32,40)
boot=boot.replace("MAX_SANDBOXES_PER_POD=1 ", f"XFS_SIZE=192G MAX_SANDBOXES_PER_POD={size} ")
boot=boot.replace('export GOTOOLCHAIN=go1.26.11','export GOTOOLCHAIN=go1.26.11')
sp.run(['bash','-n'],input=boot,text=True,check=True)
Path('boots.sh').write_text(boot)
builder=Path("native_build.py")
code=builder.read_text()+'''
pool = start.parent/"manifests/pool/firecracker-egress-pool.yaml"
spec=pool.read_text()
pin='        image: "@FASTLET_IMAGE@"'
assert spec.count(pin)==1
spec=spec.replace(pin,pin+"""
        resources:
          requests:
            cpu: 1000m
            memory: 2Gi""")
pool.write_text(spec)
'''
compile(code,"native_build.py","exec")
builder.write_text(code)
