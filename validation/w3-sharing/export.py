"""Export the Git blobs once. Runtime consumers only need their local checkout."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pair import FILES, load_pair

pin = Path(__file__).with_name("source.json")
source = json.loads(pin.read_bytes())
assert source["repository"] == "agentscope-ai/agentscope-go"
assert source["path"] == "pkg/agentscope/workspace/testdata/opensandbox"
commit = source["commit"]
assert commit == "8957712c2762bd5436059389c00dd0303a6ae810"
provenance, current, output = map(Path, sys.argv[1:])


def blob(name):
    return subprocess.check_output(["git", "-C", provenance, "show", f"{commit}:{source['path']}/{name}"])


def rejected(directory, reason):
    try:
        load_pair(directory)
    except (ValueError, FileNotFoundError) as err:
        print("REJECTED", reason, type(err).__name__)
    else:
        raise RuntimeError("unexpected match " + reason)


def export():
    output.mkdir(parents=True, exist_ok=False)
    data = {name: blob(name) for name in FILES}
    for name in FILES:
        assert data[name] == (current / source["path"] / name).read_bytes()
        assert hashlib.sha256(data[name]).hexdigest() == source["sha256"][name]
    shutil.copyfile(pin, output / pin.name)
    (output / ".gitattributes").write_bytes(
        b"case.json text eol=lf\nresponses.json text eol=lf\nsource.json text eol=lf\n"
    )
    for name, raw in data.items():
        (output / name).write_bytes(raw)
        print("SOURCE_BLOB", name, hashlib.sha256(raw).hexdigest(), len(raw))
    load_pair(output)

    with tempfile.TemporaryDirectory() as root:
        directory = Path(root) / "repository"
        shutil.copytree(output, directory)
        for name, raw in data.items():
            file = directory / name
            file.write_bytes(raw[:-1] + b" ")
            rejected(directory, name + "-one-byte")
            file.unlink()
            rejected(directory, name + "-absent")
            file.write_bytes(raw.replace(b"\n", b"\r\n"))
            rejected(directory, name + "-crlf")
            file.write_bytes(raw)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

        def git(*args):
            subprocess.run(["git", "-C", directory, "-c", "core.autocrlf=true", *args], check=True, env=env)
        git("init", "-q")
        git("add", ".")
        for name in FILES:
            (directory / name).unlink()
        git("checkout-index", "--all")
        load_pair(directory)
        print("GIT_CHECKOUT_VALID core.autocrlf=true")


if __name__ == "__main__":
    export()
