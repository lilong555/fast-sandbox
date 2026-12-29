"""Compare Rust's GetServerInfoResponse wire output with each generated Python decoder."""
import json
import os
from pathlib import Path
import runpy
import subprocess

key = "grpc_kv_events_block_size"
fixture = {"version": "test", "deployment_info": {}}
valid = [None, 0, 1, 16, 32, 64, 128, (1 << 32) - 1]
invalid = [-1, 1 << 32, 1 << 70, True, False, 16.0, "16"]
requests = [fixture] + [dict(fixture, deployment_info={key: value}) for value in valid + invalid]
payload = "\n".join(map(json.dumps, requests)) + "\n"
result = subprocess.run(
    ["rust/target/debug/examples/info_roundtrip"],
    input=payload,
    text=True,
    check=True,
    capture_output=True,
)
answers = [json.loads(v) for v in result.stdout.splitlines()]
assert len(answers) == len(requests)
assert [a is not None for a in answers] == [True] * (1 + len(valid)) + [False] * len(invalid)
tmp = Path(os.environ["RUNNER_TEMP"])
out = tmp / "results"
codes = {
    "main": tmp / "main_api.py",
    "merge": tmp / "merged_api.py",
    "regenerated": Path("python/sglang/api/v1/api_types.py"),
}
evidence = {}
for label, filename in codes.items():
    mod = runpy.run_path(str(filename))
    cls = mod["GetServerInfoResponse"]
    records = []
    for raw, rust in zip(requests, answers):
        source = rust if rust is not None else raw
        sample = raw["deployment_info"]
        value = sample.get(key)
        error = None
        try:
            obj = cls.from_json_value(json.loads(json.dumps(source)))
            assert type(obj.deployment_info.grpc_kv_events_block_size) is type(value)
            encoded = obj.to_json_value()
            if rust is not None:
                assert encoded == rust, (encoded, rust)
            assert obj.deployment_info.grpc_kv_events_block_size == value
            status = "accept"
        except mod["JsonContractError"] as exc:
            status = "json_error"
            error = str(exc)
        except TypeError as exc:
            assert "bits" in str(exc)
            status = "missing_width"
            error = str(exc)
        row = dict(field=sample, rust_accepted=rust is not None, python=status, error=error)
        print("CASE", label, json.dumps(row), flush=True)
        records.append(row)
    evidence[label] = records
(out / "parity.json").write_text(json.dumps(evidence, indent=2) + "\n")
assert all(r["python"] == ("accept" if r["rust_accepted"] else "json_error") for r in evidence["regenerated"])
assert all(r["python"] == "accept" for r in evidence["main"][:1 + len(valid)])
assert all(r["python"] == "missing_width" for r in evidence["merge"][2:])
assert all(r["python"] == "accept" for r in evidence["merge"][:2])
print("RUST_PYTHON_PARITY", len(requests), "valid", 1 + len(valid), "rejected", len(invalid))
