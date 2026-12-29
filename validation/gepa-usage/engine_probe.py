"""End-to-end optimizer check with a loopback provider and in-memory tracker sink."""

import json
import sys
import tempfile
import threading
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import gepa
from cases import Handler
from gepa.core.adapter import EvaluationBatch
from gepa.lm import LM
from gepa.logging.experiment_tracker import ExperimentTracker
from gepa.strategies.proposal_sampling import SameParentSampling
from gepa.utils.stop_condition import MaxCandidateProposalsStopper


class Task:
    propose_new_texts = None

    def evaluate(self, batch, candidate, capture_traces=False):
        answer = candidate["text"]
        quality = 0.5 if answer == "seed" else 1.0 if answer.endswith("alpha") else 0.25
        return EvaluationBatch(
            outputs=[answer] * len(batch),
            scores=[quality] * len(batch),
            trajectories=[{"evidence": "score"} for _ in batch] if capture_traces else None,
            objective_scores=None,
            num_metric_calls=len(batch),
        )

    def make_reflective_dataset(self, candidate, eval_batch, components):
        label = next(self.rows)
        return {c: [{"Feedback": label + "_fixture"}] for c in components}


class Recorder:
    def __init__(self):
        self.events = []
        self.proposals = []
        self.rows = []

    def on_proposal_end(self, event):
        self.events.append(event["metadata"])

    def select(self, proposals, state, acceptance_criterion):
        self.proposals.extend([p.metadata for p in proposals])
        return [p for p in proposals if acceptance_criterion.should_accept(p, state)]

    def table(self, table_name, columns, data):
        if table_name == "proposal_reflection_metadata":
            self.rows.extend(dict(zip(columns, a, strict=True)) for a in data)


def flow(server, version, order, fail):
    server.attempts = Counter()
    server.completed = Counter()
    server.fail = fail
    model = LM(
        "openai/gpt-4o-mini",
        api_base=f"http://127.0.0.1:{server.server_port}/v1",
        api_key="local-fixture",
        num_retries=0,
        timeout=10,
    )
    task = Task()
    task.rows = iter(order)
    rec = Recorder()
    train = [{"q": "a"}, {"q": "b"}]
    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(ExperimentTracker, "log_table", side_effect=rec.table),
        redirect_stdout(StringIO()),
        redirect_stderr(StringIO()),
    ):
        result = gepa.optimize(
            seed_candidate={"text": "seed"},
            trainset=train,
            valset=train,
            adapter=task,
            sampling_strategy=SameParentSampling(2),
            selection_strategy=rec,
            reflection_lm=model,
            reflection_minibatch_size=1,
            stop_callbacks=MaxCandidateProposalsStopper(1),
            callbacks=[rec],
            seed=0,
            display_progress_bar=False,
            run_dir=root,
        )
        assert list(Path(root).rglob("gepa_state.bin"))
        assert result.candidates == [{"text": "seed"}, {"text": "improved alpha"}], result.candidates
    assert not Path(root).exists()
    assert len(rec.events) == len(rec.proposals) == len(rec.rows) == 2, (
        len(rec.events),
        len(rec.proposals),
        len(rec.rows),
    )
    proposals = {r["proposal_id"]: r for r in rec.proposals}
    rows = {r["proposal_id"]: r for r in rec.rows}
    assert len(proposals) == len(rows) == 2
    summary = []
    for label, event in zip(order, rec.events, strict=True):
        p = event["proposal_id"]
        u = event["reflection_usage"]
        assert (
            u
            == proposals[p]["reflection_usage"]
            == json.loads(rows[p]["reflection_metadata"])["reflection_usage"]
        )
        assert u["calls"] == 1 and u["components"]["text"]["calls"] == 1
        assert u["tokens_in"] == (1000 if label == "alpha" else 2000)
        assert rows[p]["status"] == ("accepted" if label == "alpha" else "rejected")
        assert u["tokens_out"] == u["tokens_in"] // 10
        summary.append(
            dict(
                slot=p,
                task=label,
                status=rows[p]["status"],
                tokens_in=u["tokens_in"],
                tokens_out=u["tokens_out"],
                calls=u["calls"],
            )
        )
    assert model.total_tokens_in == 3000 and model.total_tokens_out == 300
    assert server.attempts == Counter({"alpha": 1 + int(fail), "beta": 1 + int(fail)})
    print(
        "OPTIMIZE",
        json.dumps(
            dict(
                revision=version,
                order=order,
                one_error=fail,
                proposals=summary,
                metadata_equal=True,
                attempts=dict(server.attempts),
                clean=True,
                reported_input=model.total_tokens_in,
                reported_output=model.total_tokens_out,
            ),
            sort_keys=True,
        ),
        flush=True,
    )


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.lock = threading.Lock()
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            for fail in [False, True]:
                for order in [["alpha", "beta"], ["beta", "alpha"]]:
                    flow(server, sys.argv[1], order, fail)
        finally:
            server.shutdown()
            t.join(timeout=5)
            assert not t.is_alive()
    print("OPTIMIZE_CLEANUP", sys.argv[1], flush=True)


if __name__ == "__main__":
    main()
