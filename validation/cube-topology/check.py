from pathlib import Path
from hashlib import sha256
p=Path("exercise.py")
assert sha256(p.read_bytes()).hexdigest()=="0ef4ced5b77b739027b76530af45806fc6bf6501cb8b3fcc32071bf00a7abd07"
s=p.read_text().split("def guest(i,tid):")[0]
s=s.replace('rec = {"event":kind,**data}', 'rec = {"event":kind,**{k:v for k,v in data.items() if k not in ("template","job","sandbox")}}')
s=s.replace('    if p.returncode:\n        raise RuntimeError','''    if p.returncode:
        text = (p.stderr + p.stdout).lower()
        if args[0]=="watch" and "failed to create cpuid" in text and "error configuring vcpu" in text:
            raise CpuIdFailure()
        if args[0]=="create-from-image" and "no healthy nodes available" in text:
            raise RuntimeError("no healthy nodes available")
        raise RuntimeError''')
s=s.replace('        raise RuntimeError(" ".join([args[0], short(p.stderr),short(p.stdout)]))','''        tags=[k for k in ("error configuring","cpuid","failed","shim task","mount","not found","denied","no such","unavailable","timeout","connection","refused","space","oom","permission","capability","unsupported","requires","version","boot","create","start","cgroup") if k in text]
        raise RuntimeError((args[0],tags))''')
s=s.replace('"--cpu","1000"','"--cpu",str(cpus*1000)')
s+=Path(__file__).with_name("check.part").read_text()
compile(s,'exercise.py','exec')
p.write_text(s)
