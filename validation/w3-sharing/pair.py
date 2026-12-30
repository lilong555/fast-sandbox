"""Check both fixture files before starting a client. No HTTP or SDK imports."""
import hashlib
import json
import re
from pathlib import Path

FILES = ("case.json", "responses.json")


def load_pair(root):
    source = json.loads((root / "source.json").read_bytes())
    if not re.fullmatch(r"[a-f0-9]{40}", source["commit"]):
        raise ValueError("need a full commit")
    if set(source["sha256"]) != set(FILES):
        raise ValueError("incomplete source record")
    data = {name: (root / name).read_bytes() for name in FILES}
    for name, raw in data.items():
        if hashlib.sha256(raw).hexdigest() != source["sha256"][name]:
            raise ValueError("wrong fixture digest: " + name)
    case, responses = (json.loads(data[name]) for name in FILES)
    if case["version"] != 1 or case["responses"] != FILES[1]:
        raise ValueError("unsupported case")
    return case, responses


if __name__ == "__main__":
    load_pair(Path.cwd())
    print("VERIFIED fixture pair")
