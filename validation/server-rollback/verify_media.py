import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
from contextlib import contextmanager

import gguf
import numpy as np
import requests

name = sys.argv[1]
assert name in ["candidate", "mechanical"]
server = Path("build/bin/llama-server").resolve()
temp = Path(os.environ["RUNNER_TEMP"])
results = temp / "media-results"
samples = temp / "fixtures"
upstream = runpy.run_path("scripts/server-test-decision.py")
results.mkdir(exist_ok=True)


@contextmanager
def instance(label, model, extra=(), fail_after=0):
    path = results / f"{name}-{label}.log"
    port = upstream["free_port"]()
    host = f"http://127.0.0.1:{port}"
    cmd = [str(server), "--host", "127.0.0.1", "--port", str(port), "-m", str(model),
           "--offline", "--no-webui", "-t", "2", "-np", "1", "--slots", "-lv", "4",
           "-c", "4096", "-b", "1024", "-ub", "1024", "--cache-ram", "0", *map(str, extra)]
    env = os.environ.copy()
    if fail_after:
        env.update(LLAMA_SERVER_DEBUG_FAIL_SLOT="0", LLAMA_SERVER_DEBUG_FAIL_AFTER=str(fail_after))
    with path.open("wb") as out:
        proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, env=env)
        try:
            for _ in range(160):
                if proc.poll() is not None:
                    raise RuntimeError("early exit")
                try:
                    if requests.get(host + "/health", timeout=1).status_code == 200:
                        break
                except requests.ConnectionError:
                    pass
                time.sleep(0.1)
            else:
                raise TimeoutError("model load")

            def call(endpoint, data=None, expected=200):
                response = requests.request("POST" if data is not None else "GET", host + endpoint,
                                            json=data, timeout=30)
                assert response.status_code == expected, (response.status_code, response.text[:400])
                return response.json()
            yield call
            assert proc.poll() is None
            call("/health")
            assert not any(x["is_processing"] for x in call("/slots"))
        except Exception:
            print(path.read_text(errors="replace")[-2500:], flush=True)
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            assert proc.poll() is not None


def log(label):
    return (results / f"{name}-{label}.log").read_text(errors="replace")


def image_trial(family, count):
    label = f"{family}-{count}"
    model, = samples.glob("tiny-" + family + "-*Q4_0.gguf")
    projection, = samples.glob("mmproj-tiny-" + family + "-*Q8_0.gguf")
    opts = ["--mmproj", projection]
    args = {"state": upstream["SENT"], "questions": {"q": upstream["q_noul"]()}}
    body = {**args, "images": [upstream["make_png"](64, 64) for _ in range(count)]}
    with instance(label + "-reference", model, opts) as call:
        initial = call("/v1/systemone", body)
        plain = call("/v1/systemone", args)
    trace = re.findall(r"MEDIA_OBS n=(\d+) text=(\d+)", log(label + "-reference"))
    assert trace and int(trace[-1][0]) == count, (label, trace)
    fail_idx = 1 + int(trace[-1][1])
    warm = []
    with instance(label, model, opts, fail_idx) as call:
        call("/v1/systemone", body, 500)
        for pause in [0.2, 0.8, 1.2]:
            time.sleep(pause)
            call("/health")
            busy = [x for x in call("/slots") if x["is_processing"]]
            assert not busy
            warm.append(len(busy))
        subsequent = call("/v1/systemone", args)
        retry = call("/v1/systemone", body)
        assert retry["answers"] == initial["answers"] and subsequent["answers"] == plain["answers"]
    text = log(label)
    assert text.count("injecting batch allocation failure:") == 1
    assert "GGML_ASSERT" not in text
    events = []
    for stage, media, alive, tokens, embd, ts in re.findall(
        r"ROLLBACK_OBS stage=(\w+) media=(\d+) alive=(\d+) tokens=(\d+) has_embd=(\d+) us=(\d+)", text
    ):
        events.append(dict(stage=stage, media=int(media), ref_alive=int(alive), tokens=int(tokens),
                           has_embd=int(embd), time_us=int(ts)))
    print("MEDIA_EVENTS", name, label, json.dumps(events), flush=True)
    assert events[0]["stage"] == "exception" and events[0]["media"] == count and events[0]["ref_alive"] == 1
    assert events[1]["stage"] == "rollback" and events[1]["tokens"] == 0
    assert events[-1]["stage"] == "clear" and events[-1]["media"] == events[-1]["ref_alive"] == 0
    idle = [e for e in events if e["stage"] == "idle"]
    assert idle and events[-1]["time_us"] - events[0]["time_us"] >= 2100000
    record = dict(variant=name, model=family, images=count, fail_after=fail_idx,
                  observations=events, polls=len(warm), text_matches=True, image_matches=True, healthy=True)
    print("IMAGE_TEST", json.dumps(record), flush=True)
    assert all(e["media"] == (count if name == "mechanical" else 0) for e in [events[1], *idle])
    assert all(e["has_embd"] == e["ref_alive"] == int(name == "mechanical") for e in idle)


def adapter_trial():
    model = samples / "stories260K-f32.gguf"
    adapter = temp / f"adapter-{name}.gguf"
    reader = gguf.GGUFReader(model)
    target = "blk.0.attn_v.weight"
    tensor, = [e for e in reader.tensors if e.name == target]
    n_in, n_out = map(int, tensor.shape)
    invoke = [70, 80, 90]
    writer = gguf.GGUFWriter(adapter, "llama")
    writer.add_type(gguf.GGUFType.ADAPTER)
    writer.add_string(gguf.Keys.Adapter.TYPE, "lora")
    writer.add_float32(gguf.Keys.Adapter.LORA_ALPHA, 4.0)
    writer.add_key_value(gguf.Keys.Adapter.ALORA_INVOCATION_TOKENS, invoke,
                         gguf.GGUFValueType.ARRAY, gguf.GGUFValueType.UINT32)
    rng = np.random.default_rng(847)
    for key, shape in [("a", (4, n_in)), ("b", (n_out, 4))]:
        writer.add_tensor(target + ".lora_" + key, rng.normal(scale=0.5, size=shape).astype(np.float32))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()
    extra = ["--lora", adapter]
    body = dict(id_slot=0, prompt=[1, 10, 20, 30, 40, 50, 60, *invoke, 100, 110], seed=42, temperature=0.0,
                return_tokens=True, ignore_eos=True, n_predict=24, cache_prompt=True)
    with instance("adapter-base", model) as call:
        no_lora = call("/completion", body)["tokens"]
    with instance("adapter-reference", model, extra) as call:
        reference = call("/completion", body)["tokens"]
    assert len(no_lora) == len(reference) == 24 and no_lora != reference
    with instance("adapter-recover", model, extra, 2) as call:
        call("/completion", body, 500)
        slots = call("/slots")
        assert slots[0]["n_prompt_tokens"] == 0 and not slots[0]["is_processing"]
        first = call("/completion", body)
        second = call("/completion", body)
        assert first["tokens"] == second["tokens"] == reference
    text = log("adapter-recover")
    assert text.count("injecting batch allocation failure:") == 1
    assert "ROLLBACK_PRE active=0.000 saved=1.000 start=7" in text
    assert "ROLLBACK_ADAPTER active=1.000 saved=-1.000" in text
    print("ALORA_TEST", json.dumps(dict(variant=name, matches=24, base_differences=sum(a!=b for a,b in zip(no_lora, reference)),
                                        scale=1, prompt_tokens_before_retry=0, first=first["timings"]["prompt_n"],
                                        second=second["timings"]["prompt_n"])), flush=True)


failures = []
for func, args in [(image_trial, ("d1-Omni-2B", 1)), (image_trial, ("d1-Omni-2B", 2)),
                   (image_trial, ("clef-omni", 1)), (adapter_trial, ())]:
    try:
        func(*args)
    except Exception:
        import traceback
        traceback.print_exc()
        failures.append((func.__name__, args))
assert not failures, failures
