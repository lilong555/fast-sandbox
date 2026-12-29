"""Use the actual batch client, proposer fallback, counters and stop condition on loopback."""

import json
import logging
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import gepa.lm
from gepa.lm import LM
from gepa.proposer.reflective_mutation.reflective_mutation import (
    ReflectiveMutationProposer,
)
from gepa.utils.stop_condition import MaxReflectionCostStopper

assert Path(gepa.lm.__file__).resolve() == (Path.cwd() / "src/gepa/lm.py").resolve()
logging.disable(logging.ERROR)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions", self.path
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = json.dumps(body["messages"])
        key = "alpha" if "alpha_fixture" in text else "beta"
        assert key + "_fixture" in text
        with self.server.lock:
            self.server.attempts[key] += 1
            failed = self.server.fail and key == "beta" and self.server.attempts[key] == 1
            if not failed:
                self.server.completed[key] += 1
        if failed:
            code = 400
            response = {
                "error": {
                    "message": "one failed fixture request",
                    "type": "invalid_request_error",
                    "param": None,
                    "code": "test_case",
                }
            }
        else:
            code = 200
            scale = {"alpha": 1, "beta": 2}[key]
            response = dict(
                id="chatcmpl-test-" + key,
                object="chat.completion",
                created=int(time.time()),
                model="gpt-4o-mini",
                choices=[
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "```\nimproved " + key + "\n```"},
                        "finish_reason": "stop",
                    }
                ],
                usage=dict(
                    prompt_tokens=1000 * scale, completion_tokens=100 * scale, total_tokens=1100 * scale
                ),
            )
        payload = json.dumps(response).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def run(label, server, order, fail, threshold):
    server.fail = fail
    server.attempts = Counter()
    server.completed = Counter()
    lines = []
    lm = LM(
        "openai/gpt-4o-mini",
        api_key="test-client",
        num_retries=0,
        api_base=f"http://127.0.0.1:{server.server_port}/v1",
        timeout=10,
    )
    proposer = ReflectiveMutationProposer(
        logger=SimpleNamespace(log=lines.append),
        trainset=[{}],
        adapter=SimpleNamespace(propose_new_texts=None),
        candidate_selector=None,
        module_selector=None,
        batch_sampler=None,
        perfect_score=None,
        skip_perfect_score=False,
        experiment_tracker=None,
        reflection_lm=lm,
    )
    jobs = [({"text": key + "_fixture"}, {"text": [{"Feedback": "improve"}]}, ["text"]) for key in order]
    out = proposer._propose_texts_batch_safe(jobs)
    assert all(item is not None for item in out), [x[:125] for x in lines]
    assert [x[0]["text"] for x in out] == ["improved " + key for key in order], str([x[0] for x in out])[:230]
    assert server.attempts == Counter({"alpha": 1 + int(fail), "beta": 1 + int(fail)}), dict(server.attempts)
    assert server.completed == Counter({"alpha": 1 + int(fail), "beta": 1})
    used = {key: x[3].get("reflection_usage", {}) for key, x in zip(order, out, strict=True)}
    if label != "main":
        assert {key: v["tokens_in"] for key, v in used.items()} == {"alpha": 1000, "beta": 2000}
    else:
        assert all(not v for v in used.values())
    assert lm.total_cost > 0
    threshold = threshold or lm.total_cost * 3.5 / 3
    stopped = MaxReflectionCostStopper(threshold, lm)(None)
    record = dict(
        version=label,
        order=order,
        one_error=fail,
        requests=dict(server.attempts),
        successful=dict(server.completed),
        reported_input=lm.total_tokens_in,
        reported_output=lm.total_tokens_out,
        generated_input=3000 + 1000 * int(fail),
        accounting_usd=lm.total_cost,
        stop_usd=threshold,
        stopped=stopped,
        per_proposal=used,
    )
    partial = label == "proposal" and fail and order[0] == "alpha"
    assert lm.total_tokens_in == (4000 if partial else 3000)
    assert lm.total_tokens_out == (400 if partial else 300)
    assert stopped == partial
    print("ACCOUNT", json.dumps(record, sort_keys=True), flush=True)
    return threshold


def main(label):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.lock = threading.Lock()
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            threshold = run(label, server, ["alpha", "beta"], False, None)
            for _ in range(3):
                for keys in (["alpha", "beta"], ["beta", "alpha"]):
                    run(label, server, keys, True, threshold)
        finally:
            server.shutdown()
            t.join(timeout=4)
            assert not t.is_alive()
    print("CLOSED_LOOPBACK", label)


if __name__ == "__main__":
    main(sys.argv[1])
