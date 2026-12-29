"""Read test results without retaining response contents in the summary."""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

out = Path(sys.argv[1])
suites = {}
for key in ("recovery", "slots", "pressure", "draft", "control"):
    cases = ET.parse(out / f"{key}.xml").findall(".//testcase")
    failed = [x.attrib["name"] for x in cases if x.find("failure") is not None]
    errors = [x.attrib["name"] for x in cases if x.find("error") is not None]
    skipped = [x.attrib["name"] for x in cases if x.find("skipped") is not None]
    shots = []
    for log in sorted((out / key).glob("*/server.log")):
        if log.parent.is_symlink():
            continue
        text = log.read_text(errors="replace")
        match = re.findall(r"injecting batch allocation failure: id_slot = (\d+), other_tokens = (\d+)", text)
        if match:
            shots.append(dict(case=log.parent.name, count=len(match), slot=int(match[0][0]), other=int(match[0][1]),
                              assertion=[s[-180:] for s in text.splitlines() if "GGML_ASSERT" in s][:1],
                              draft=any("draft" in s and ("drafted" in s or "accepted" in s or "n_draft" in s) for s in text.splitlines())))
    rec = dict(suite=key, total=len(cases), failed=failed, errors=errors, skipped=skipped, injections=shots)
    print("RESULT", json.dumps(rec), flush=True)
    suites[key] = rec
(out / "summary.json").write_text(json.dumps(suites, indent=2))
assert suites["recovery"]["total"] == 19 and suites["control"]["total"] == suites["draft"]["total"] == 8
assert suites["slots"]["total"] > 20 and suites["pressure"]["total"] >= 14
for key, suite in suites.items():
    assert not suite["errors"]
    if key in ("recovery", "draft", "control"):
        assert len(suite["injections"]) == 8 and all(r["count"] == 1 for r in suite["injections"])
    if key == "control":
        assert suite["failed"]
    else:
        assert not suite["failed"]
