"""Use the same template builder and cleanup driver as the release checks."""
from hashlib import sha256
from pathlib import Path

p = Path("exercise.py")
assert sha256(p.read_bytes()).hexdigest() == "0ef4ced5b77b739027b76530af45806fc6bf6501cb8b3fcc32071bf00a7abd07"
s = p.read_text().split("def guest(i,tid):")[0]
s = s.replace('rec = {"event":kind,**data}', 'rec = {"event":kind,**{k:v for k,v in data.items() if k not in ("template","job","sandbox")}}')
s += Path(__file__).with_name("kvm.part").read_text()
compile(s, str(p), "exec")
p.write_text(s)
