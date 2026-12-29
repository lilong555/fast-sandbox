"""Apply the three upstream changes in order and verify the complete Git tree."""

import json
import os
from pathlib import Path
import subprocess as sp


def git(*args, patch=None):
    return sp.check_output(["git", *args], input=patch, timeout=100)


refs = json.loads(Path(__file__).with_name("refs.json").read_text())
assert git("rev-parse", "HEAD").decode().strip() == refs["base"]
assert git("write-tree").decode().strip() == refs["base_tree"]
expected = refs["base_tree"]
if os.environ["BUILD"] == "combined":
    for pr in refs["prs"]:
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            "https://github.com/kubernetes-sigs/agent-sandbox.git",
            pr["ancestor"],
            pr["head"],
        )
        delta = git("diff", "--binary", "--full-index", pr["ancestor"], pr["head"])
        git("apply", "--index", "-", patch=delta)
        print(pr["number"], pr["head"])
    git("diff", "--cached", "--check")
    expected = refs["tree"]
    src = Path("extensions/controllers/sandboxclaim_controller.go").read_text()
    assert (
        src.index("if isSandboxFinished(adopted)")
        < src.index("sandboxPodEndingReason(adopted)")
        < src.index("if isSandboxReady(adopted)")
    )
tree = git("write-tree").decode().strip()
assert tree == expected, (tree, expected)
print("SOURCE_TREE", tree)
