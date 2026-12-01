"""Mandatory evaluator admission, without Docker or real model calls."""

import base64
import hashlib
import json

import pytest

from gtoc_bench import ROOT
from gtoc_bench.config import load_config
from gtoc_bench.evaluator_preflight import check, controls
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import read_events


@pytest.mark.parametrize("problem", ["gtoc11", "gtoc12", "gtoc13", "gtocx"])
def test_real_route_before_budget_does_not_count_canaries_as_solutions(
    tmp_path, monkeypatch, problem
):
    cfg = load_config(ROOT / "configs/codex.yaml")
    cfg["problem"] = problem
    runner = Runner(create_run(cfg, tmp_path))
    answers = {
        hashlib.sha256(data).hexdigest(): (name, score) for name, data, score in controls(problem)
    }
    replies, sent = [], []

    def send(kind, **frame):
        sent.append((kind, frame))
        if kind == "validate":
            assert frame["preflight"] is True
            data = base64.b64decode(frame["body"])
            digest = hashlib.sha256(data).hexdigest()
            status, score = answers[digest]
            runner.receive_verdict(
                frame["id"],
                {"status": status, "score": score, "artifact_sha256": digest, "native_status": 0},
            )
        elif kind == "reply":
            replies.append(json.loads(base64.b64decode(frame["body"])))

    def invoke(container, data, identity):
        runner.request_slots.acquire()
        runner.handle(
            {
                "id": "http-" + identity,
                "path": "/evaluate",
                "method": "POST",
                "headers": {"x-gtoc-submission-id": identity},
                "body": base64.b64encode(data).decode(),
            }
        )
        result = replies[-1]
        return {
            "returncode": 0 if result["status"] == "valid" else 2,
            "output": json.dumps(result),
            "timed_out": False,
            "truncated": False,
        }

    monkeypatch.setattr(runner, "send", send)
    monkeypatch.setattr("gtoc_bench.evaluator_preflight.invoke", invoke)
    try:
        check(runner)
        assert runner.budget.started is None and runner.budget.reason is None
        assert runner.best is None and runner.budget.tokens == 0
        assert runner.evaluator_control is None and not runner.verdicts
        assert not list((runner.path / "submissions").glob("*/receipt.json"))
        assert len([kind for kind, frame in sent if kind == "validate"]) == 2
        report = json.loads((runner.path / "evaluator-preflight.json").read_text())
        assert report["status"] == "passed" and report["model_turns"] == 0
        assert [c["status"] for c in report["controls"]] == ["valid", "invalid"]
        events = list(read_events(runner.path / "events.jsonl"))
        assert not any(e["type"] in {"submission_accepted", "submission_evaluated"} for e in events)
        runner.store.integrity()
        assert (
            "evaluator-preflight.json"
            in json.loads((runner.path / "integrity.json").read_text())["files"]
        )
    finally:
        runner.pool.shutdown()


@pytest.mark.parametrize(
    "fault",
    ["cli_permissions", "judge_failure", "all_valid", "wrong_score", "wrong_run", "no_roundtrip"],
)
def test_preflight_failure_retains_evidence_and_unspent_budget(tmp_path, monkeypatch, fault):
    runner = Runner(create_run(load_config(ROOT / "configs/codex.yaml"), tmp_path))
    count = 0

    def invoke(container, data, identity):
        nonlocal count
        count += 1
        status, score = ("valid", 0) if count == 1 or fault == "all_valid" else ("invalid", None)
        if fault == "cli_permissions":
            return {"returncode": 1, "output": "PermissionError: gtoc_bench/cli.py"}
        if fault == "judge_failure":
            status, score = "validator_error", None
        if fault == "wrong_score":
            score = 123
        result = {
            "status": status,
            "score": score,
            "artifact_sha256": hashlib.sha256(data).hexdigest(),
            "preflight": True,
            "run_id": "other-run" if fault == "wrong_run" else runner.path.name,
        }
        if fault != "no_roundtrip":
            runner.evaluator_control["result"] = result
        return {"returncode": 0 if status == "valid" else 2, "output": json.dumps(result)}

    monkeypatch.setattr("gtoc_bench.evaluator_preflight.invoke", invoke)
    try:
        with pytest.raises(RuntimeError, match="Evaluator preflight failed"):
            check(runner)
        assert runner.budget.started is None and runner.budget.tokens == 0
        assert runner.budget.reason == "infrastructure_failure"
        assert runner.best is None and runner.evaluator_control is None
        report = json.loads((runner.path / "evaluator-preflight.json").read_text())
        assert report["status"] == "failed" and report["error"] and report["controls"]
        assert "output" in report["controls"][-1]
    finally:
        runner.pool.shutdown()


@pytest.mark.parametrize(
    "bad_id,bad_data,started", [(True, False, False), (False, True, False), (False, False, True)]
)
def test_probe_admission_is_one_shot_hash_bound_and_never_available_during_run(
    tmp_path, bad_id, bad_data, started
):
    runner = Runner(create_run(load_config(ROOT / "configs/codex.yaml"), tmp_path))
    data = b"control"
    runner.evaluator_control = {"id": "a" * 32, "sha256": hashlib.sha256(data).hexdigest()}
    if started:
        runner.budget.start()
    try:
        with pytest.raises(ValueError, match="one-shot"):
            runner.evaluate_control(
                data + (b"x" if bad_data else b""), "b" * 32 if bad_id else "a" * 32
            )
        assert not runner.verdicts and runner.best is None
    finally:
        runner.pool.shutdown()
