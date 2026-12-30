"""Use the existing one-slot deployment and cleanup checks with a pinned T6 client."""
from pathlib import Path
from hashlib import sha256
import subprocess as sp

def pinned(name, digest):
    p=Path("../cold-budgets")/name
    assert sha256(p.read_bytes()).hexdigest()==digest
    return p.read_text()

run=pinned("run.py","a695604f58b400bd432567f4c8c19698c89942369fe8cf5e122424237107764b")
boot=pinned("boots.sh","78383d671f1655a13de711c6d2abfd3d86f67f1ffbba401fa4af097bbb9aadbc")
build=pinned("native_build.py","a79ce46d610a3043bb25d5601420005313afc3effab479fe8a9e5dd7336644c3")

def swap(source, first, last, new):
    start=source.index(first)
    end=source.index(last,start)
    return source[:start]+new+source[end:]

run=swap(run,'def emit(', 'def error_code(', '''def emit(event, **info):
    with lock:
        for k in ("template", "sandbox", "path", "uid", "resource_version", "candidates"):
            info.pop(k,None)
        if event not in ("native","cr") or (event=="native" and info.get("method")!="GET"):
            print("T6",json.dumps(dict(unix_ns=time.time_ns(),event=event,trial=phase,**info)),flush=True)


''')
run=swap(run,"def trial():","def stop(proc):",Path("trial.part").read_text()+"\n\n")
run=run.replace('"8Gi"', '"4Gi"').replace('"paired")','"timed","timed30")')
run=run.replace('            ident = obj.get("id")','            gate(self.command, r.status, obj, data)\n            ident = obj.get("id")')
run=run.replace('if variant != "default":', 'if variant not in ("default", "timed30"):')
run=run.replace('        phase = "cold"','        client_call(None)\n        phase = "cold"')
run=run.replace('        print("CHECKED", json.dumps(rows), flush=True)','        emit("checked", creates=len(rows), unique=len(previous_crs))')
run=run.replace('            print(json.dumps(row))','            row.pop("sandbox_id",None)\n            print("ADAPTER",json.dumps(row))')
assert 'gate(self.command' in run and 'client_call(None)' in run and '"4Gi"' in run
assert run.count('"timed"')>=3
compile(run,"run.py","exec")
boot=swap(boot,'    grep -Eiv ','    exit 1\n}', '    echo "deployment failed"\n')
boot=boot.replace('"$W/venv/bin/pip" install -q e2b==2.62.1','"$W/venv/bin/pip" install -q --only-binary=:all: e2b==2.62.1')
sp.run(["bash","-n"],input=boot,text=True,check=True)
for name,text in {"boots.sh":boot,"run.py":run,"native_build.py":build}.items():
    Path(name).write_text(text)
