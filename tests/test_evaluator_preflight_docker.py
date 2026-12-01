"""Actual UID-1000 CLI and protected judges; synthetic model provider only."""

import hashlib
import json
import os
import shlex
import subprocess
import uuid

import pytest
from fake_provider import FakeProvider

from gtoc_bench import ROOT
from gtoc_bench.config import load_config
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import read_events

IMAGE = os.environ.get("GTOC_TEST_IMAGE")
pytestmark = [pytest.mark.docker, pytest.mark.skipif(not IMAGE, reason="GTOC_TEST_IMAGE required")]


def configuration(tmp_path, provider, image, problem="gtoc12"):
    cfg = load_config(ROOT / "configs/codex.yaml")
    key = tmp_path / "synthetic.env"
    key.write_text("OPENAI_API_KEY=synthetic-evaluator-preflight\n")
    key.chmod(0o600)
    cfg["provider"].update(base_url=provider.url, env_file=str(key))
    cfg["problem"] = problem
    cfg["environment"]["image"] = image
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["recovery"]["clock_policy"] = "continuous_wall"
    cfg["budget"] = {"wall_seconds": 90, "token_limit": None}
    return cfg


@pytest.mark.parametrize("problem", ["gtoc11", "gtoc12", "gtoc13", "gtocx"])
def test_every_problem_checks_real_cli_before_any_model_turn_without_scoring_controls(
    tmp_path, problem
):
    # Also prove that known-answer trajectories and temporary controls do not
    # become solution material readable by the model after preflight.
    command = "/opt/conda/bin/python -c " + shlex.quote(
        "from pathlib import Path; "
        "assert not list(Path('/tmp').glob('gtoc-preflight-*')); "
        "\ntry: Path('/opt/gtoc/environments/judge-checks/"
        + problem
        + "/valid.txt').read_bytes()\n"
        "except PermissionError: pass\n"
        "else: raise AssertionError('preflight solution exposed to agent')\n"
    )
    provider = FakeProvider(tool_command=command)
    cfg = configuration(tmp_path, provider, IMAGE, problem)
    run = create_run(cfg, tmp_path / "results")
    try:
        assert Runner(run, prompt="Execute the synthetic test command and finish.").run() == 0
        summary = json.loads((run / "summary.json").read_text())
        report = json.loads((run / "evaluator-preflight.json").read_text())
        assert summary["stop_reason"] == "agent_finished" and summary["best_score"] is None
        assert report["status"] == "passed" and report["problem"] == problem
        assert report["client_identity"] == "1000:1000" and report["judge_identity"] == "1001:1001"
        assert [c["status"] for c in report["controls"]] == ["valid", "invalid"]
        assert not list((run / "submissions").glob("*/receipt.json"))
        events = list(read_events(run / "events.jsonl"))
        types = [e["type"] for e in events]
        assert (
            types.index("evaluator_preflight")
            < types.index("run_started")
            < types.index("model_request_received")
        )
        assert provider.calls and report["model_turns"] == 0
        seal = json.loads((run / "integrity.json").read_text())["files"]
        assert (
            seal["evaluator-preflight.json"]
            == hashlib.sha256((run / "evaluator-preflight.json").read_bytes()).hexdigest()
        )
    finally:
        provider.close()


@pytest.mark.parametrize("fault", ["cli_unreadable", "cli_not_executable", "judge_not_executable"])
def test_broken_cli_or_judge_prevents_all_inference_and_preserves_budget(tmp_path, fault):
    actions = {
        "cli_unreadable": "chmod 0600 /opt/gtoc/src/gtoc_bench/cli.py && rm -f /opt/gtoc/src/gtoc_bench/__pycache__/cli.*.pyc",
        "cli_not_executable": "chmod 0644 /usr/local/bin/gtoc",
        "judge_not_executable": "chmod 0644 /opt/gtoc/problems/gtoc12/validator/GTOC12_Verify",
    }
    image = "gtoc-bench:test-evaluator-fault-" + uuid.uuid4().hex[:12]
    recipe = f"FROM {IMAGE}\nUSER root\nRUN {actions[fault]}\n"
    build = subprocess.run(
        ["docker", "build", "--platform", "linux/amd64", "-t", image, "-"],
        input=recipe,
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert build.returncode == 0, build.stderr
    provider = FakeProvider()
    run = create_run(configuration(tmp_path, provider, image), tmp_path / "results")
    try:
        assert Runner(run, prompt="Must never start the model.").run() == 1
        summary = json.loads((run / "summary.json").read_text())
        assert summary["stop_reason"] == "infrastructure_failure"
        assert summary["known_tokens"] == 0 and summary["elapsed_seconds"] == 0
        assert summary["remaining_seconds"] == cfg_budget(run)
        assert not provider.calls
        events = list(read_events(run / "events.jsonl"))
        assert not any(
            e["type"] in {"run_started", "model_request_received", "agent_command"} for e in events
        )
        report = json.loads(
            (
                run
                / (
                    "validator-preflight.json"
                    if fault == "judge_not_executable"
                    else "evaluator-preflight.json"
                )
            ).read_text()
        )
        assert report["status"] == "failed" and report["error"]
    finally:
        provider.close()
        subprocess.run(["docker", "image", "rm", image], capture_output=True, timeout=30)


def cfg_budget(run):
    return json.loads((run / "launch.json").read_text())["budget"]["wall_seconds"]
