"""Real native container admission with synthetic host metadata and no model turn."""

import json
import os

import pytest

from gtoc_bench import ROOT
from gtoc_bench.budget import Budget
from gtoc_bench.codex_native import NativeCodex
from gtoc_bench.config import load_config
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import read_events

IMAGE = os.environ.get("GTOC_TEST_IMAGE")
pytestmark = [pytest.mark.docker, pytest.mark.skipif(not IMAGE, reason="GTOC_TEST_IMAGE required")]


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra"])
def test_native_admission_reaches_budget_without_container_model_catalog(
    tmp_path, monkeypatch, model
):
    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    cfg["model"].update(id=model, reasoning="max")
    cfg["environment"]["image"] = IMAGE
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["recovery"]["clock_policy"] = "continuous_wall"
    cfg["budget"] = {"wall_seconds": 60, "token_limit": None}
    reached, turns = [], []

    def metadata(native):
        native.store.write(
            "provider-model.json",
            {"model": model, "supportedReasoningEfforts": [{"reasoningEffort": "max"}]},
        )
        return {"auth_method": "codex_subscription", "account_ref": "synthetic"}

    def before_clock(budget):
        reached.append(True)
        assert budget.started is None
        raise RuntimeError("Synthetic preflight completed before the experiment clock")

    def forbidden_turn(*args):
        turns.append(True)
        raise AssertionError("Inference must never start in this admission test")

    monkeypatch.setattr(NativeCodex, "preflight", metadata)
    monkeypatch.setattr(NativeCodex, "start", forbidden_turn)
    monkeypatch.setattr(Budget, "start", before_clock)
    run = create_run(cfg, tmp_path / "checks")
    assert (
        Runner(run).run() == 1
    )  # Deliberate, recorded stop immediately before starting the clock.
    assert reached == [True] and not turns
    summary = json.loads((run / "summary.json").read_text())
    assert summary["known_tokens"] == summary["elapsed_seconds"] == 0
    assert summary["remaining_seconds"] == 60
    assert json.loads((run / "evaluator-preflight.json").read_text())["status"] == "passed"
    assert json.loads((run / "native-executor-preflight.json").read_text())["status"] == "passed"
    compatibility = json.loads((run / "model-compatibility.json").read_text())
    assert compatibility["status"] == "compatible" and compatibility["model"] == model
    assert compatibility["source"] == "official_codex_native_catalog"
    assert not any(e["type"] == "run_started" for e in read_events(run / "events.jsonl"))
