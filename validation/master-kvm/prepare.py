"""Use the same template builder and cleanup driver as the release checks."""
from hashlib import sha256
from pathlib import Path

p = Path("exercise.py")
assert sha256(p.read_bytes()).hexdigest() == "0ef4ced5b77b739027b76530af45806fc6bf6501cb8b3fcc32071bf00a7abd07"
s = p.read_text().split("def guest(i,tid):")[0]
s = s.replace('rec = {"event":kind,**data}', 'rec = {"event":kind,**{k:v for k,v in data.items() if k not in ("template","job","sandbox")}}')
s=s.replace('    if p.returncode:\n        raise RuntimeError','    if p.returncode:\n        text=(p.stderr+p.stdout).lower()\n        observed=[tag for tag in ("cpuid","error configuring vcpu","cube.sock","docker.io","no healthy nodes","no available","unavailable","precondition","no route","missing","not found","failed to run container","failed to create shim task","agent failed","connect refused","connection refused","permission denied","no space","deadline","no such file or directory","failed to start","network","xfs","canceled","not ready","timeout") if tag in text]\n        emit("cli_failure",operation=args[0],signals=observed)\n        raise RuntimeError')
s=s.replace('emit("cli_failure",operation=args[0],signals=observed)', '''port_tags=[k for k in ("8089","8090","18090","18091","18092","9999","443","80") if re.search(r":"+k+r"(?:\\D|$)",text)]
        emit("cli_failure",operation=args[0],signals=observed,services=port_tags)''')
s += Path(__file__).with_name("kvm.part").read_text()
compile(s, str(p), "exec")
p.write_text(s)
