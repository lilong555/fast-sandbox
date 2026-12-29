"""Exercise the same public client cases on each integration tree."""
import hashlib
import json
import os
import subprocess as sp
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
refs = json.loads((here / "refs.json").read_text())
repo = Path("repo").resolve()
client = repo / "libraries/typescript/packages/client"
source = os.environ["SOURCE"]
expected = refs["tree"] if source == "main" else refs[source]["tree"]
assert source in ("main", "own", "all")


def git(*args):
    return sp.check_output(["git", *args], cwd=repo, text=True).strip()


def prepare():
    assert git("rev-parse", "HEAD") == refs["main"]
    assert git("write-tree") == refs["tree"]
    for number, pr in refs["pulls"].items():
        patch = here / (number + ".diff")
        assert hashlib.sha256(patch.read_bytes()).hexdigest() == pr["sha256"]
        if source != "main" and number in refs[source]["numbers"]:
            git("apply", "--index", str(patch))
    assert git("write-tree") == expected
    git("diff", "--cached", "--check")
    print("TREE_OK", source, expected)


def test(files, label):
    path = (repo.parent / (label + ".json")).resolve()
    output = sp.run(
        ["pnpm", "exec", "vitest", "run", *files, "--reporter=json", "--outputFile=" + str(path)],
        cwd=client, timeout=150
    )
    result = json.loads(path.read_text())
    assert len(result["testResults"]) == len(files), result
    data = {}
    for group in result["testResults"]:
        failed = [a["title"] for a in group["assertionResults"] if a["status"] == "failed"]
        if failed:
            for row in group["assertionResults"]:
                if row["status"] == "failed":
                    print("CONTROL", row["title"], str(row["failureMessages"])[:240])
        data[Path(group["name"]).name] = {
            "failed": failed,
            "passed": sum(a["status"] == "passed" for a in group["assertionResults"])
        }
    print("PROBE", label, json.dumps(data))
    assert result["numPendingTests"] == 0 and result["numTodoTests"] == 0
    assert output.returncode == (1 if result["numFailedTests"] else 0)
    return data


def probe():
    assert git("write-tree") == expected
    normal = [
        "tests/unit/client/code-mode-connector.test.ts",
        "tests/unit/transport/initial-tool-discovery.test.ts",
    ]
    extra = "tests/unit/transport/discovery-cleanup-combination.test.ts"
    observer = "tests/unit/transport/discovery-observation.test.ts"
    assert not (client / extra).exists() and not (client / observer).exists()
    try:
        if source == "main":
            for number in ["3016", "3043"]:
                git("apply", "--include=libraries/typescript/packages/client/tests/*", str(here / (number + ".diff")))
        report = test(normal, "discovery")
        (client / extra).write_bytes((here / "verify-cleanup.ts").read_bytes())
        release = test([extra], "cleanup")
        (client / observer).write_text((here / "verify-cleanup.ts").read_text().split("describe.each(")[0] +
                                       (here / "observe.ts").read_text())
        sp.run(["pnpm", "exec", "vitest", "run", observer, "--reporter=verbose"], cwd=client, check=True, timeout=150)
        if source == "main":
            assert len(report[Path(normal[0]).name]["failed"]) == 5
            assert len(report[Path(normal[1]).name]["failed"]) == 6
        else:
            assert not any(info["failed"] for info in report.values())
        assert len(release[Path(extra).name]["failed"]) == (0 if source == "all" else 4)
    finally:
        for name in [extra, observer]:
            (client / name).unlink(missing_ok=True)
        if source == "main":
            git("restore", "--", str(client / normal[0]))
            (client / normal[1]).unlink(missing_ok=True)
    git("diff", "--exit-code")
    assert git("write-tree") == expected
    print("PROBE_OK", source, expected)


if __name__ == "__main__":
    {"prepare": prepare, "probe": probe}[sys.argv[1]]()
