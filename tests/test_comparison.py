"""Independent trials, continuation accounting, pricing and historical insertion."""

import json
import os
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from gtoc_bench.comparison import (
    build_comparison,
    digest,
    export_comparison,
    historical_table,
    load_report_config,
)
from gtoc_bench.comparison_interactive import SCRIPT, SCRIPT_HASH
from gtoc_bench.pricing import PriceLedger, load_prices
from gtoc_bench.storage import RunStore, read_events, write_json


def catalog():
    return {
        "schema_version": 1,
        "as_of": "2026-11-02",
        "currency": "USD",
        "models": {
            "test-model": {
                "source": "https://example.com/prices",
                "input": 2,
                "cached_input": 0.2,
                "cache_write": 2.5,
                "cache_write_long": 4,
                "output": 10,
            }
        },
        "aliases": {},
    }


def fixture_run(
    base,
    rid,
    score,
    *,
    elapsed=100,
    wall=100,
    parent=None,
    prior_seconds=0,
    prior_tokens=0,
    tokens=100,
    stop="agent_finished",
    receipt=10,
    reasoning="max",
    agent="codex",
    version="0.164.0",
    model="test-model",
    usage=None,
):
    path = base / rid
    store = RunStore(path)
    config = {
        "problem": "gtoc12",
        "agent": {"id": agent, "version": version},
        "model": {"id": model, "reasoning": reasoning},
        "provider": {"id": "test", "auth_method": "api_key"},
        "budget": {"wall_seconds": wall, "token_limit": None},
        "hardware": {"cpus": 2},
    }
    store.write(
        "manifest.json",
        {
            "run_id": rid,
            "config": config,
            "image_id": "sha256:image",
            "configuration_id": "configuration",
            "resolved_conditions": {"hardware": {"logical_cpus": 2}},
        },
    )
    store.event("run_started", elapsed_seconds=0)
    usage = usage or {
        "input_tokens": tokens,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "quality": "reported",
        "raw": {},
    }
    store.event("model_request_finished", elapsed_seconds=5, request_id="request1", usage=usage)
    verdict = {
        "submission_id": rid + "-candidate",
        "status": "valid",
        "score": score,
        "received_elapsed_seconds": receipt,
        "known_tokens": tokens,
        "usage_pending": False,
        "unknown_usage_requests": 0,
    }
    store.event(
        "submission_evaluated",
        elapsed_seconds=receipt + 0.2,
        submission_id=verdict["submission_id"],
        verdict=verdict,
    )
    store.write(
        "summary.json",
        {
            "run_id": rid,
            "state": "interrupted" if stop == "infrastructure_failure" else "completed",
            "elapsed_seconds": elapsed,
            "wall_seconds": wall,
            "token_limit": None,
            "known_tokens": tokens,
            "unknown_usage_requests": 0,
            "best_score": score,
            "stop_reason": stop,
            **({"parent_run_id": parent.name} if parent else {}),
        },
    )
    if parent:
        store.write(
            "continuation.json",
            {
                "parent_run_id": parent.name,
                "prior_elapsed_seconds": prior_seconds,
                "prior_known_tokens": prior_tokens,
                "parent_integrity_sha256": digest(parent / "integrity.json"),
                "original_budget": {"wall_seconds": 100, "token_limit": None},
            },
        )
    store.write(
        "integrity.json",
        {"algorithm": "sha256", "files": {"manifest.json": digest(path / "manifest.json")}},
    )
    (path / "exports").mkdir()
    (path / "exports/audit.html").write_text("<!doctype html><title>Fixture audit</title>")
    return path


def fixture_recovered_run(base, rid="recovered", score=30):
    path = fixture_run(base, rid, score, stop="time_limit")
    summary = json.loads((path / "summary.json").read_text())
    (path / "summary.json").unlink()
    (path / "integrity.json").unlink()
    shutil.rmtree(path / "exports")
    write_json(path / "status.json", summary | {"state": "finalizing"})
    sid = rid + "-candidate"
    solution = path / "submissions" / sid / "solution.txt"
    solution.parent.mkdir(parents=True)
    solution.write_text("Frozen solution bytes")
    verdict = {
        "status": "valid",
        "score": score,
        "artifact_sha256": digest(solution),
        "received_elapsed_seconds": 10,
        "known_tokens": 100,
    }
    store = RunStore(path)
    store.event("validation_late_verdict", elapsed_seconds=80, submission_id=sid, verdict=verdict)
    store.event("model_cancel_requested", elapsed_seconds=100.01, reason="time_limit")
    store.event(
        "model_request_finished",
        elapsed_seconds=100.02,
        request_id="cancelled",
        usage={"input_tokens": 0, "output_tokens": 0, "quality": "unknown"},
    )
    store.event("agent_exit", elapsed_seconds=117, returncode=-9)
    stop = base / f"{rid}-stop.json"
    write_json(stop, {"run_id": rid, "processes_stopped": True})
    revalidation = base / f"{rid}-revalidation.json"
    write_json(
        revalidation,
        {"run_id": rid, "submission_id": sid, "image_id": "sha256:image", "verdict": verdict},
    )
    record = base / "comparison-recoveries" / f"{rid}.json"
    write_json(
        record,
        {
            "schema_version": 1,
            "kind": "comparison_recovery",
            "run_id": rid,
            "run_path": path.name,
            "processes_stopped": True,
            "note": "Budget exhausted; finalization failed; best independently revalidated.",
            "source_sha256": {
                name: digest(path / name)
                for name in ("manifest.json", "status.json", "events.jsonl")
            },
            "evidence": [
                {"role": role, "path": p.name, "sha256": digest(p)}
                for role, p in [("stop_confirmation", stop), ("best_revalidation", revalidation)]
            ],
        },
    )
    return path, record


def test_research_time_extension_is_not_compared_as_original_budget(tmp_path):
    parent = fixture_run(tmp_path, "parent", 20, stop="time_limit")
    child = fixture_run(
        tmp_path,
        "child",
        30,
        parent=parent,
        wall=30,
        elapsed=30,
        prior_seconds=100,
        prior_tokens=100,
    )
    path = child / "continuation.json"
    lineage = json.loads(path.read_text())
    lineage["budget_extensions"] = [
        {"parent_run_id": parent.name, "additional_seconds": 30, "reason": "Technical recovery"}
    ]
    write_json(path, lineage)
    fixture_run(tmp_path, "unmodified", 10)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert [x["evaluation_id"] for x in report["evaluations"]] == ["parent", "unmodified"]
    original = report["evaluations"][0]
    assert original["best_score"] == 20 and original["observed_seconds"] == 100
    assert [segment["run_id"] for segment in original["segments"]] == ["parent"]
    assert any("explicit time extension" in note for note in original["price_notes"])
    assert {
        "root_run_id": "parent",
        "reason": "explicit_research_time_extension",
        "excluded_segment_run_ids": ["child"],
        "original_budget_prefix_included": True,
    } in report["excluded"]


def test_extension_excludes_all_descendants_but_preserves_earlier_continuation(tmp_path):
    parent = fixture_run(tmp_path, "parent", 10, elapsed=40, stop="infrastructure_failure")
    child = fixture_run(
        tmp_path,
        "child",
        20,
        parent=parent,
        wall=60,
        elapsed=60,
        prior_seconds=40,
        prior_tokens=100,
    )
    extension = fixture_run(
        tmp_path,
        "extension",
        30,
        parent=child,
        wall=30,
        elapsed=30,
        prior_seconds=100,
        prior_tokens=200,
    )
    path = extension / "continuation.json"
    lineage = json.loads(path.read_text())
    lineage["budget_extensions"] = [{"parent_run_id": "child", "additional_seconds": 30}]
    write_json(path, lineage)
    later = fixture_run(
        tmp_path,
        "later",
        40,
        parent=extension,
        wall=30,
        elapsed=30,
        prior_seconds=130,
        prior_tokens=300,
    )
    lineage = json.loads((later / "continuation.json").read_text())
    lineage["budget_extensions"] = [{"parent_run_id": "child", "additional_seconds": 30}]
    write_json(later / "continuation.json", lineage)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert len(report["evaluations"]) == 1
    evaluation = report["evaluations"][0]
    assert evaluation["best_score"] == 20 and evaluation["observed_seconds"] == 100
    assert [s["run_id"] for s in evaluation["segments"]] == ["parent", "child"]
    assert report["excluded"][0]["excluded_segment_run_ids"] == ["extension", "later"]


@pytest.mark.parametrize("compressed", [False, True])
def test_recovered_budget_and_usage_preserve_failed_finalization_and_originals(
    tmp_path, compressed
):
    run, record = fixture_recovered_run(tmp_path)
    if compressed:
        from gtoc_bench.submission_artifacts import save_submission

        solution = next(run.glob("submissions/*/solution.txt"))
        save_submission(solution.parent, solution.read_bytes())
        solution.unlink()
    before = {str(p): digest(p) for p in tmp_path.rglob("*") if p.is_file()}
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    trial = report["evaluations"][0]
    assert trial["best_score"] == 30 and trial["time_horizon"] == 100
    assert trial["candidate_count"] == 1 and trial["protocol_finished"]
    assert trial["known_tokens"] == 100 and trial["unknown_usage_requests"] == 1
    assert trial["recovered_finalization"] and trial["price_partial"]
    segment = trial["segments"][0]
    assert segment["state"] == "recovered"
    assert segment["post_run_recovery"]["record_sha256"] == digest(record)
    group = report["panels"][0]["groups"][0]
    assert group["completed_evaluations"] == group["recovered_evaluations"] == 1
    assert not (run / "summary.json").exists() and not (run / "integrity.json").exists()
    assert json.loads((run / "status.json").read_text())["state"] == "finalizing"
    assert before == {str(p): digest(p) for p in tmp_path.rglob("*") if p.is_file()}


def test_missing_summary_is_reported_and_partial_provider_run_is_not_finished(tmp_path):
    run, record = fixture_recovered_run(tmp_path)
    record.unlink()
    fixture_run(tmp_path, "sol", 20, elapsed=70, stop="provider_unavailable")
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert len(report["evaluations"]) == 1
    trial = report["evaluations"][0]
    assert trial["evaluation_id"] == "sol" and trial["time_horizon"] == 70
    assert not trial["protocol_finished"] and not trial["recovered_finalization"]
    assert {"run_id": run.name, "path": str(run), "reason": "missing_final_summary"} in report[
        "excluded"
    ]


@pytest.mark.parametrize("change", ["source", "stopped", "score", "elapsed", "symlink"])
def test_recovery_rejects_changed_sources_unconfirmed_stop_or_invalid_revalidation(
    tmp_path, change
):
    run, record_path = fixture_recovered_run(tmp_path)
    record = json.loads(record_path.read_text())
    if change == "source":
        with (run / "events.jsonl").open("a") as stream:
            stream.write(" ")
    elif change == "stopped":
        record["processes_stopped"] = False
    elif change == "score":
        item = record["evidence"][1]
        evidence = tmp_path / item["path"]
        data = json.loads(evidence.read_text())
        data["verdict"]["score"] = 999
        write_json(evidence, data)
        item["sha256"] = digest(evidence)
    elif change == "elapsed":
        status = json.loads((run / "status.json").read_text()) | {"elapsed_seconds": 99}
        write_json(run / "status.json", status)
        record["source_sha256"]["status.json"] = digest(run / "status.json")
    else:
        link = tmp_path / "linked-run"
        link.symlink_to(run, target_is_directory=True)
        record["run_path"] = link.name
    write_json(record_path, record)
    with pytest.raises(ValueError, match="[Rr]ecovery|recover"):
        build_comparison(tmp_path, catalog(), minimum_seconds=1)


def test_three_segments_and_duplicate_are_one_evaluation_with_exact_offsets(tmp_path):
    base = tmp_path / "results"
    parent = fixture_run(base, "parent", 2, elapsed=20, tokens=100, stop="infrastructure_failure")
    child = fixture_run(
        base,
        "child",
        5,
        elapsed=30,
        wall=80,
        tokens=200,
        parent=parent,
        prior_seconds=20,
        prior_tokens=100,
        stop="infrastructure_failure",
    )
    fixture_run(
        base,
        "grandchild",
        9,
        elapsed=40,
        wall=50,
        tokens=50,
        parent=child,
        prior_seconds=50,
        prior_tokens=300,
    )
    shutil.copytree(parent, base / "copy-parent")
    # Files created by an agent are data only and are not walked/imported.
    (parent / "workspace").mkdir()
    (parent / "workspace/solver.py").write_text("raise RuntimeError('must never execute')")
    report = build_comparison(base, catalog(), minimum_seconds=1)
    assert len(report["evaluations"]) == len(report["duplicate_copies"]) == 1
    trial = report["evaluations"][0]
    assert len(trial["segments"]) == 3 and trial["best_score"] == 9
    assert trial["observed_seconds"] == 90 and trial["time_horizon"] == 100
    assert trial["known_tokens"] == 350 and trial["known_usd"] == pytest.approx(350 * 2e-6)
    assert [p["seconds"] for p in trial["points"]] == [10, 30, 60]
    assert [p["known_tokens"] for p in trial["points"]] == [100, 300, 350]
    assert [p["known_usd"] for p in trial["points"]] == pytest.approx([0.0002, 0.0006, 0.0007])
    assert report["panels"][0]["groups"][0]["maximum_scores"] == {
        "n": 1,
        "mean": 9,
        "stddev": None,
        "min": 9,
        "max": 9,
    }


def test_mean_sample_dispersion_and_common_horizon_avoid_survivor_bias(tmp_path):
    fixture_run(tmp_path, "one", 10, tokens=100, receipt=10)
    fixture_run(
        tmp_path, "two", 20, tokens=200, elapsed=40, stop="infrastructure_failure", receipt=30
    )
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    group = report["panels"][0]["groups"][0]
    assert group["maximum_scores"]["mean"] == 15
    assert group["maximum_scores"]["stddev"] == pytest.approx(50**0.5)
    assert group["completed_evaluations"] == 1
    assert group["curves"]["seconds"]["common_horizon"] == 40
    at10 = next(p for p in group["curves"]["seconds"]["rows"] if p["seconds"] == 10)
    assert at10["mean"] == 5 and at10["n"] == 2
    assert group["curves"]["known_tokens"]["common_horizon"] == 100
    assert group["curves"]["seconds"]["rows"][-1]["mean"] == 15


def test_latest_late_verdict_replaces_provisional_error_and_keeps_receipt_time(tmp_path):
    path = fixture_run(tmp_path, "late", 10)
    # A subsequent canonical correction is authoritative, not a second candidate.
    store = RunStore(path)
    store.event(
        "validation_late_verdict",
        elapsed_seconds=70,
        submission_id="late-candidate",
        verdict={
            "status": "valid",
            "score": 10,
            "received_elapsed_seconds": 8,
            "known_tokens": 100,
        },
    )
    result = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"][0]
    assert result["candidate_count"] == 1 and result["points"][0]["seconds"] == 8
    assert result["activity"]["admissions_per_decile"] == [1] + [0] * 9
    assert result["activity"]["improvements_per_decile"] == [1] + [0] * 9


def test_improvements_keep_the_previous_best_and_count_all_admitted_submissions(tmp_path):
    parent = fixture_run(tmp_path, "parent", 10, elapsed=42, receipt=8, stop="provider_unavailable")
    child = fixture_run(
        tmp_path,
        "child",
        10,
        elapsed=58,
        wall=58,
        parent=parent,
        prior_seconds=42,
        prior_tokens=100,
        receipt=10,
    )
    store = RunStore(child)
    for sid, status, score, when in [
        ("lower", "valid", 9, 11),
        ("invalid", "invalid", 99, 15),
        ("better", "valid", 12, 28),
    ]:
        # The actual receipt can fall across the boundary from its acceptance log entry.
        store.event("submission_accepted", elapsed_seconds=when - 0.001, submission_id=sid)
        store.event(
            "submission_evaluated",
            elapsed_seconds=when + 1,
            submission_id=sid,
            verdict={
                "status": status,
                "score": score,
                "received_elapsed_seconds": when,
                "known_tokens": 100,
            },
        )
    store.event("submission_accepted", elapsed_seconds=35, submission_id="pending")
    store.event("submission_accepted", elapsed_seconds=57.9, submission_id="cut")
    store.event(
        "submission_rejected",
        elapsed_seconds=58,
        submission_id="cut",
        reason="cutoff_during_persistence",
    )
    store.event(
        "submission_evaluated",
        elapsed_seconds=0,
        submission_id="control",
        preflight=True,
        verdict={"status": "valid", "score": 150, "received_elapsed_seconds": 0},
    )
    store.write(
        "summary.json", json.loads((child / "summary.json").read_bytes()) | {"best_score": 12}
    )
    (evaluation,) = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"]
    counts = evaluation["validations"]
    assert counts["attempts"] == 6 and counts["valid"] == 4 and counts["without_verdict"] == 1
    assert counts["improvements"] == 2 and counts["improvement_fraction"] == pytest.approx(2 / 6)
    assert evaluation["activity"]["admissions_per_decile"] == [1, 0, 0, 0, 0, 3, 0, 2, 0, 0]
    assert evaluation["activity"]["improvements_per_decile"] == [1, 0, 0, 0, 0, 0, 0, 1, 0, 0]


def test_missing_parent_forks_bad_offsets_conflicting_copies_and_cycles_fail(tmp_path):
    parent = fixture_run(tmp_path, "parent", 2, elapsed=20, stop="infrastructure_failure")
    child = fixture_run(
        tmp_path, "child", 5, wall=80, elapsed=70, parent=parent, prior_seconds=20, prior_tokens=100
    )
    isolated = tmp_path / "isolated"
    shutil.copytree(child, isolated / "child")
    with pytest.raises(ValueError, match="Missing parent"):
        build_comparison(isolated, catalog(), minimum_seconds=1)
    shutil.rmtree(isolated)
    other = fixture_run(
        tmp_path,
        "other-child",
        7,
        wall=80,
        elapsed=70,
        parent=parent,
        prior_seconds=20,
        prior_tokens=100,
    )
    with pytest.raises(ValueError, match="Branched"):
        build_comparison(tmp_path, catalog(), minimum_seconds=1)
    shutil.rmtree(other)
    continuation = json.loads((child / "continuation.json").read_text())
    continuation["prior_known_tokens"] = 99
    write_json(child / "continuation.json", continuation)
    with pytest.raises(ValueError, match="offsets disagree"):
        build_comparison(tmp_path, catalog(), minimum_seconds=1)
    continuation["prior_known_tokens"] = 100
    write_json(child / "continuation.json", continuation)
    copy_path = tmp_path / "copy-parent"
    shutil.copytree(parent, copy_path)
    summary = json.loads((copy_path / "summary.json").read_text())
    summary["best_score"] = 999
    write_json(copy_path / "summary.json", summary)
    with pytest.raises(ValueError, match="Conflicting copies"):
        build_comparison(tmp_path, catalog(), minimum_seconds=1)
    shutil.rmtree(copy_path)
    store = RunStore(parent)
    store.write("continuation.json", {"parent_run_id": "child"})
    with pytest.raises(ValueError, match="cycle"):
        build_comparison(tmp_path, catalog(), minimum_seconds=1)


def test_budgets_and_reasoning_are_not_averaged_together(tmp_path):
    fixture_run(tmp_path, "max", 10)
    fixture_run(tmp_path, "low", 20, reasoning="low")
    fixture_run(tmp_path, "other-budget", 30, wall=200, elapsed=200)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert len(report["panels"]) == 2
    assert [len(p["groups"]) for p in report["panels"]] == [2, 1]
    assert all(g["maximum_scores"]["n"] == 1 for p in report["panels"] for g in p["groups"])


@pytest.mark.parametrize("other_agent", [False, True])
def test_clock_policies_are_compared_together_with_original_conditions(tmp_path, other_agent):
    fixture_run(tmp_path, "continuous", 10)
    paused = fixture_run(tmp_path, "paused", 20)
    manifest = json.loads((paused / "manifest.json").read_text())
    manifest["config"]["recovery"] = {"clock_policy": "provider_wait"}
    if other_agent:
        manifest["config"]["agent"] = {"id": "swe_agent", "version": "1.1.0"}
    write_json(paused / "manifest.json", manifest)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert len(report["panels"]) == 1
    panel = report["panels"][0]
    assert panel["clock_policies"] == ["continuous_wall", "provider_wait"]
    assert len(panel["groups"]) == (2 if other_agent else 1)
    assert all(
        c["plotted_evaluations"] == c["total_evaluations"] == 2 for c in panel["coverage"].values()
    )
    assert {e["clock_policy"] for e in report["evaluations"]} == {
        "continuous_wall",
        "provider_wait",
    }


def test_explicit_ram_change_keeps_the_chain_and_all_series_in_one_comparison(tmp_path):
    parent = fixture_run(tmp_path, "parent", 1, elapsed=40, stop="infrastructure_failure")
    child = fixture_run(
        tmp_path, "child", 2, parent=parent, elapsed=60, prior_seconds=40, prior_tokens=100
    )
    data = json.loads((child / "continuation.json").read_text())
    data["resource_changes"] = {"memory_gb": {"before": 40, "after": 96, "explicit_override": True}}
    write_json(child / "continuation.json", data)
    fixture_run(tmp_path, "independent", 3)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=0)
    evaluation = next(e for e in report["evaluations"] if e["evaluation_id"] == "parent")
    assert len(evaluation["segments"]) == 2 and not evaluation["homogeneous_resources"]
    assert len(report["panels"]) == 1
    panel = report["panels"][0]
    assert not panel["homogeneous_resources"]
    assert panel["groups"][0]["maximum_scores"]["n"] == 2


def test_harness_means_use_root_maxima_with_unequal_repetitions_and_versions(tmp_path):
    parent = fixture_run(tmp_path, "parent", 2, elapsed=40, stop="infrastructure_failure")
    fixture_run(
        tmp_path,
        "child",
        20,
        parent=parent,
        elapsed=60,
        wall=60,
        prior_seconds=40,
        prior_tokens=100,
    )
    shutil.copytree(parent, tmp_path / "duplicate-parent")
    fixture_run(tmp_path, "codex-repeat", 10)
    fixture_run(tmp_path, "codex-new-version", 80, version="0.165.0")
    for index, score in enumerate([30, 50, 70]):
        fixture_run(tmp_path, f"swe-{index}", score, agent="swe_agent", version="1.1.0")
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    comparison = report["panels"][0]["harness_comparisons"][0]
    assert comparison["harness_count"] == 2 and comparison["evaluation_count"] == 6
    assert comparison["model"] == "test-model" and comparison["reasoning"] == "max"
    rows = {(h["agent"], h["agent_version"]): h for h in comparison["harnesses"]}
    codex = rows["codex", "0.164.0"]
    assert codex["maximum_scores"]["n"] == 2
    assert codex["maximum_scores"]["mean"] == 15
    assert codex["maximum_scores"]["stddev"] == pytest.approx(50**0.5)
    assert set(codex["evaluation_ids"]) == {"parent", "codex-repeat"}
    assert rows["codex", "0.165.0"]["maximum_scores"]["mean"] == 80
    swe = rows["swe_agent", "1.1.0"]
    assert swe["maximum_scores"]["n"] == 3 and swe["maximum_scores"]["mean"] == 50
    assert swe["maximum_scores"]["stddev"] == 20


@pytest.mark.parametrize("difference", ["model", "reasoning", "budget", "version_only"])
def test_harness_section_requires_same_model_effort_budget_and_distinct_harnesses(
    tmp_path, difference
):
    fixture_run(tmp_path, "one", 10)
    options = {"agent": "swe_agent", "version": "1.1.0"}
    if difference == "model":
        options["model"] = "other-model"
    elif difference == "reasoning":
        options["reasoning"] = "low"
    elif difference == "budget":
        options["wall"] = 200
    else:
        options = {"agent": "codex", "version": "0.165.0"}
    fixture_run(tmp_path, "two", 20, **options)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    assert all(not p["harness_comparisons"] for p in report["panels"])


def test_historical_positions_ignore_other_agent_rows_and_handle_ties(tmp_path):
    write_json(
        tmp_path / "gtoc12/official-final.json",
        {
            "source_url": "https://example.com/ranking",
            "entries": [
                {"team": "Human A", "official_rank": 1, "official_score": 20},
                {"team": "Human B", "official_rank": 2, "official_score": 10},
            ],
        },
    )
    groups = [
        {
            "label": "Agent " + str(score),
            "maximum_scores": {"mean": score, "max": score + 1, "n": 2, "stddev": 1},
        }
        for score in (25, 15, 10)
    ]
    table = historical_table("gtoc12", groups, tmp_path)
    assert [g["historical_rank_mean"] for g in groups] == [1, 2, 2]
    assert [g["historical_rank_best"] for g in groups] == [1, 2, 2]
    assert next(r for r in table["rows"] if r["name"] == "Human B")["historical_rank"] == 2


@pytest.mark.parametrize(
    ("cached", "details", "unknown"),
    [
        (None, {}, True),
        (0, {}, True),  # Older runs recorded zero even when Parley omitted the field.
        (0, {"prompt_tokens_details": {"cached_tokens": 0}}, False),
    ],
)
def test_absent_cache_usage_is_reported_as_unknown(tmp_path, cached, details, unknown):
    fixture_run(
        tmp_path,
        "run",
        30,
        usage={
            "input_tokens": 100,
            "output_tokens": 0,
            "cached_input_tokens": cached,
            "quality": "reported",
            "raw": {"prompt_tokens": 100} | details,
        },
    )
    (trial,) = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"]
    assert trial["known_tokens"] == 100
    assert trial["known_usd"] == pytest.approx(0.0002)
    assert trial["token_breakdown"].get("input_with_unknown_cache", 0) == (100 if unknown else 0)
    assert trial["price_partial"] is unknown
    assert not trial["axis_status"]["known_tokens"]["partial"]
    assert any("Unknown input cache usage" in note for note in trial["price_notes"]) is unknown


def test_pricing_cache_categories_long_context_and_no_reasoning_double_count():
    rates = catalog()
    rates["models"]["test-model"]["long_context"] = {
        "threshold": 100,
        "input_multiplier": 2,
        "output_multiplier": 1.5,
    }
    ledger = PriceLedger(rates)
    usage = {
        "input_tokens": 100,
        "cached_input_tokens": 40,
        "output_tokens": 10,
        "reasoning_tokens": 7,
        "quality": "reported",
        "raw": {"input_tokens_details": {"cache_write_tokens": 20}},
    }
    assert ledger.charge("test-model", "one", usage) == pytest.approx(
        (40 * 2 + 40 * 0.2 + 20 * 2.5 + 10 * 10) / 1e6
    )
    usage["input_tokens"] = 101
    assert ledger.charge("test-model", "two", usage) == pytest.approx(
        ((41 * 2 + 40 * 0.2 + 20 * 2.5) * 2 + 10 * 10 * 1.5) / 1e6
    )
    assert ledger.charge("missing-model", "unknown", usage) is None
    assert ledger.charge("test-model", "unbilled", {"quality": "not_billed"}) == 0


def test_native_usage_repeated_updates_and_final_reconciliation_are_not_billed_twice():
    rates = catalog()
    rate = rates["models"]["test-model"]
    ledger = PriceLedger(rates)
    raw = {
        "input_tokens": 2,
        "cache_read_input_tokens": 10,
        "cache_creation_input_tokens": 8,
        "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 8},
        "output_tokens": 4,
    }
    usage = {
        "input_tokens": 20,
        "cached_input_tokens": 10,
        "output_tokens": 4,
        "raw": raw,
        "source": "official_claude_cli",
        "quality": "reported",
    }
    assert ledger.charge("test-model", "message", usage) == pytest.approx(
        (
            2 * rate["input"]
            + 10 * rate["cached_input"]
            + 8 * rate["cache_write_long"]
            + 4 * rate["output"]
        )
        / 1e6
    )
    assert (
        ledger.charge("test-model", "message", usage | {"input_tokens": 0, "output_tokens": 0}) == 0
    )
    later = usage | {"input_tokens": 0, "output_tokens": 6, "raw": raw | {"output_tokens": 10}}
    assert ledger.charge("test-model", "message", later) == pytest.approx(60e-6)
    final = {
        "input_tokens": 3,
        "cache_read_input_tokens": 10,
        "cache_creation_input_tokens": 8,
        "output_tokens": 10,
    }
    assert ledger.charge(
        "test-model",
        "final",
        usage | {"input_tokens": 1, "output_tokens": 0, "raw": final},
        {"cumulative_reconciliation": True},
    ) == pytest.approx(2e-6)
    assert (
        ledger.charge(
            "test-model",
            "final",
            usage | {"input_tokens": 0, "output_tokens": 0, "raw": final},
            {"cumulative_reconciliation": True},
        )
        == 0
    )


@pytest.mark.parametrize("schema,distributed", [(None, False), (2, False), (2, True)])
def test_native_curves_require_response_usage_instead_of_a_final_session_jump(
    tmp_path, schema, distributed
):
    path = fixture_run(tmp_path, "native", 10, tokens=4010, agent="claude_code", version="2.1.308")
    original = list(read_events(path / "events.jsonl"))
    verdict = original[-1]["verdict"] | {"known_tokens": 4010 if distributed else 11}
    (path / "events.jsonl").unlink()
    store = RunStore(path)
    initial = {
        "input_tokens": 10,
        "output_tokens": 1,
        "cached_input_tokens": 0,
        "source": "official_claude_cli",
        "quality": "reported" if schema is None else "partial",
        "raw": {"input_tokens": 10, "output_tokens": 1},
    }
    if schema:
        initial.update(accounting_schema=schema, scope="response", temporal_quality="observed")
    store.event("model_request_finished", elapsed_seconds=5, request_id="m1", usage=initial)
    if distributed:
        final = initial | {
            "input_tokens": 0,
            "output_tokens": 3999,
            "raw": {"input_tokens": 10, "output_tokens": 4000},
        }
        store.event("model_request_finished", elapsed_seconds=8, request_id="m1", usage=final)
        store.event(
            "model_request_finished",
            elapsed_seconds=8.1,
            request_id="m1",
            usage=final | {"output_tokens": 0, "quality": "reported"},
        )
    store.event(
        "submission_evaluated",
        elapsed_seconds=10.2,
        submission_id=verdict["submission_id"],
        verdict=verdict,
    )
    correction = initial | {
        "input_tokens": 0,
        "output_tokens": 0 if distributed else 3999,
        "quality": "reported",
        "raw": {"input_tokens": 10, "output_tokens": 4000},
    }
    if schema:
        correction.update(
            scope="session_reconciliation",
            temporal_quality="observed" if distributed else "unattributed",
        )
    store.write(
        "requests/final/metadata.json",
        {"returned_model": "test-model", "cumulative_reconciliation": True},
    )
    store.event("model_request_finished", elapsed_seconds=99, request_id="final", usage=correction)
    store.integrity()
    trial = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"][0]
    assert trial["best_score"] == 10 and trial["known_tokens"] == 4010
    assert trial["known_usd"] == pytest.approx((10 * 2 + 4000 * 10) / 1e6)
    assert trial["axis_status"]["seconds"]["available"]
    for axis in ("known_tokens", "known_usd"):
        assert trial["axis_status"][axis]["available"] is distributed
    if distributed:
        assert not trial["price_partial"] and trial["pending_native_usage_responses"] == 0
    else:
        assert trial["usage_timeline_issues"]


def test_native_output_updates_keep_the_original_long_context_price():
    rates = catalog()
    rates["models"]["test-model"]["long_context"] = {
        "threshold": 100,
        "input_multiplier": 2,
        "output_multiplier": 1.5,
    }
    ledger = PriceLedger(rates)
    raw = {"input_tokens": 110, "output_tokens": 1}
    first = {
        "input_tokens": 110,
        "output_tokens": 1,
        "source": "official_claude_cli",
        "quality": "partial",
        "raw": raw,
    }
    ledger.charge("test-model", "message", first)
    update = first | {"input_tokens": 0, "output_tokens": 9, "raw": raw | {"output_tokens": 10}}
    assert ledger.charge("test-model", "message", update) == pytest.approx(9 * 10 * 1.5 / 1e6)


def test_anthropic_api_usage_prices_both_cache_ttls_without_native_deduplication():
    ledger = PriceLedger(catalog())
    usage = {
        "input_tokens": 20,
        "cached_input_tokens": 10,
        "output_tokens": 4,
        "quality": "reported",
        "raw": {
            "input_tokens": 2,
            "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 8,
            "cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 5},
            "output_tokens": 4,
        },
    }
    expected = (2 * 2 + 10 * 0.2 + 3 * 2.5 + 5 * 4 + 4 * 10) / 1e6
    assert ledger.charge("test-model", "api-one", usage) == pytest.approx(expected)
    assert ledger.charge("test-model", "api-two", usage) == pytest.approx(expected)


def test_openai_cache_writes_use_the_reported_retention():
    ledger = PriceLedger(catalog())
    usage = {
        "input_tokens": 100,
        "cached_input_tokens": 40,
        "output_tokens": 10,
        "raw": {
            "input_tokens_details": {
                "cache_write_tokens": 20,
                "cache_write_tokens_details": {"ttl_30m_tokens": 8, "ttl_12h_tokens": 12},
            }
        },
    }
    price = ledger.charge("test-model", "request", usage)
    assert ledger.priced_tokens == {
        "input": 40,
        "cached_input": 40,
        "cache_write": 8,
        "cache_write_long": 12,
        "output": 10,
    }
    assert price == pytest.approx((40 * 2 + 40 * 0.2 + 8 * 2.5 + 12 * 4 + 10 * 10) / 1e6)
    assert sum(ledger.category_usd.values()) == pytest.approx(price)
    assert not ledger.estimated


def test_fable_charge_matches_official_client_receipt_across_native_updates():
    # Aggregate counters and list-price USD from the completed GTOC12 CLI result.
    ledger = PriceLedger(
        {
            "models": {
                "claude-fable-5-1": {
                    "input": 10,
                    "cached_input": 0.25,
                    "cache_write": 12.5,
                    "cache_write_long": 20,
                    "output": 50,
                }
            }
        }
    )
    raw = {
        "input_tokens": 4770,
        "cache_read_input_tokens": 46696821,
        "cache_creation_input_tokens": 489207,
        "cache_creation": {"ephemeral_1h_input_tokens": 489207, "ephemeral_5m_input_tokens": 0},
        "output_tokens": 7,
    }
    usage = {
        "source": "official_claude_cli",
        "input_tokens": 47190798,
        "output_tokens": 7,
        "cached_input_tokens": 46696821,
        "raw": raw,
    }
    first = ledger.charge("claude-fable-5-1", "m", usage)
    final = ledger.charge(
        "claude-fable-5-1",
        "m",
        usage
        | {
            "input_tokens": 0,
            "output_tokens": 393478,
            "raw": raw | {"output_tokens": 393485},
        },
    )
    assert ledger.category_usd == pytest.approx(
        {
            "input": 0.0477,
            "cached_input": 11.67420525,
            "cache_write": 0,
            "cache_write_long": 9.78414,
            "output": 19.67425,
        }
    )
    assert first + final == pytest.approx(41.18029525)


def test_prices_are_offline_editable_finite_and_missing_rates_are_not_free(tmp_path):
    path = tmp_path / "prices.yaml"
    path.write_text(yaml.safe_dump(catalog()))
    first = load_prices(path)
    changed = catalog()
    changed["models"]["test-model"]["output"] *= 2
    path.write_text(yaml.safe_dump(changed))
    assert first["sha256"] != load_prices(path)["sha256"]
    changed["models"]["test-model"]["input"] = float("nan")
    path.write_text(yaml.safe_dump(changed))
    with pytest.raises(ValueError, match="Invalid input"):
        load_prices(path)
    expired = catalog()
    expired["models"]["test-model"]["valid_through"] = "2026-11-01"
    path.write_text(yaml.safe_dump(expired))
    with pytest.raises(ValueError, match="validity"):
        load_prices(path)
    fixture_run(tmp_path / "results", "one", 10)
    empty = catalog() | {"models": {}}
    report = build_comparison(tmp_path / "results", empty, minimum_seconds=1)
    trial = report["evaluations"][0]
    assert trial["known_usd"] is None and trial["unpriced_observations"] == 1
    assert not report["panels"][0]["groups"][0]["curves"]["known_usd"]["available"]


def test_missing_price_has_explicit_coverage_without_hiding_other_axes(tmp_path):
    fixture_run(tmp_path, "known", 10)
    missing = fixture_run(tmp_path, "missing", 20)
    manifest = json.loads((missing / "manifest.json").read_text())
    manifest["config"]["model"]["id"] = "unpriced-model"
    write_json(missing / "manifest.json", manifest)
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    panel = report["panels"][0]
    for axis in ("maximum", "seconds", "known_tokens"):
        assert panel["coverage"][axis]["plotted_series"] == 2
    price = panel["coverage"]["known_usd"]
    assert price["total_series"] == 2 and price["plotted_series"] == 1
    assert len(price["missing_series"]) == 1
    assert "unpriced-model" in price["missing_series"][0]["reason"]
    assert "Missing API rate" in price["missing_series"][0]["reason"]


def test_priced_repetitions_stay_visible_when_another_repetition_has_no_price(tmp_path):
    fixture_run(tmp_path, "priced", 10)
    missing = fixture_run(tmp_path, "unpriced", 20)
    write_json(missing / "requests/request1/metadata.json", {"returned_model": "unpriced-model"})
    report = build_comparison(tmp_path, catalog(), minimum_seconds=1)
    group = report["panels"][0]["groups"][0]
    price = group["curves"]["known_usd"]
    assert group["maximum_scores"]["mean"] == 15
    assert price["available"] and price["partial"] and price["n"] == 1 and price["n_total"] == 2
    assert price["included_evaluation_ids"] == ["priced"]
    assert price["excluded_evaluations"][0]["evaluation_id"] == "unpriced"
    assert price["rows"][-1]["mean"] == 10
    assert group["curves"]["known_tokens"]["n"] == 2


def test_model_display_order_is_fixed_data_and_not_score_inference(tmp_path):
    for rid, model, score in [("small", "small-model", 99), ("large", "large-model", 1)]:
        path = fixture_run(tmp_path, rid, score)
        manifest = json.loads((path / "manifest.json").read_text())
        manifest["config"]["model"]["id"] = model
        write_json(path / "manifest.json", manifest)
    prices = catalog() | {"model_order": ["large-model", "small-model"]}
    report = build_comparison(tmp_path, prices, minimum_seconds=1)
    assert [g["model"] for g in report["panels"][0]["groups"]] == ["large-model", "small-model"]


def test_repricing_changes_cost_without_changing_scores_tokens_or_source_files(tmp_path):
    run = fixture_run(tmp_path, "one", 10)
    before = {p.name: digest(p) for p in run.iterdir() if p.is_file()}
    original = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"][0]
    changed = catalog()
    changed["models"]["test-model"]["input"] *= 3
    repriced = build_comparison(tmp_path, changed, minimum_seconds=1)["evaluations"][0]
    assert repriced["known_usd"] == pytest.approx(original["known_usd"] * 3)
    assert repriced["best_score"] == original["best_score"]
    assert repriced["known_tokens"] == original["known_tokens"]
    assert before == {p.name: digest(p) for p in run.iterdir() if p.is_file()}


def test_cli_report_is_interactive_offline_and_preserves_canonical_inputs(tmp_path):
    base, output = tmp_path / "results", tmp_path / "comparison"
    one = fixture_run(base, "one", 10)
    RunStore(one).event("submission_accepted", elapsed_seconds=25, submission_id="no-verdict")
    fixture_run(base, "two", 20)
    fixture_recovered_run(base)
    fixture_run(base, "swe", 15, agent="swe_agent", version="1.1.0")
    missing = fixture_run(base, "unpriced", 40)
    manifest = json.loads((missing / "manifest.json").read_text())
    manifest["config"]["model"]["id"] = "unpriced-model"
    write_json(missing / "manifest.json", manifest)
    before = {str(p): digest(p) for p in base.rglob("*") if p.is_file()}
    prices = tmp_path / "prices.yaml"
    prices.write_text(yaml.safe_dump(catalog()))
    # The report must run without network or provider credentials, including
    # recovery, charts and explanations. It never executes workspace scripts.
    guard = tmp_path / "network-guard"
    guard.mkdir()
    marker = guard / "loaded.txt"
    (guard / "sitecustomize.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('network disabled')\n"
        "def deny_network(event, args):\n"
        "    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname'}:\n"
        "        raise RuntimeError('Network forbidden during comparison')\n"
        "sys.addaudithook(deny_network)\n"
    )
    script = base / "one/workspace/solver.py"
    script.parent.mkdir()
    script.write_text("raise RuntimeError('Agent code must not run')\n")
    before[str(script)] = digest(script)
    env = {k: v for k, v in os.environ.items() if not k.endswith("API_KEY")}
    env["PYTHONPATH"] = str(guard) + os.pathsep + env.get("PYTHONPATH", "")
    worker = subprocess.run(
        [
            sys.executable,
            "-m",
            "gtoc_bench",
            "compare",
            "--results",
            str(base),
            "--output",
            str(output),
            "--prices",
            str(prices),
            "--min-wall-seconds",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert worker.returncode == 0, worker.stdout + worker.stderr
    assert marker.read_text() == "network disabled"
    data = json.loads((output / "comparison.json").read_text())
    group = data["panels"][0]["groups"][0]
    assert group["maximum_scores"]["mean"] == 20
    assert group["recovered_evaluations"] == 1
    assert not (output / "figures").exists()
    assert len(list((output / "evaluations").iterdir())) == 5
    for name in ("summary.csv", "runs.csv", "curves.csv", "coverage.csv", "harnesses.csv"):
        assert (output / name).is_file()
    html = (output / "index.html").read_text()
    # One fixed script authorized by hash; the data block is inert JSON.
    assert html.count("<script>") == 1 and f"<script>{SCRIPT}</script>" in html
    assert f"script-src 'sha256-{SCRIPT_HASH}'" in html and "connect-src 'none'" in html
    payload = re.search(r'<script type="application/json" id="report-data">(.*?)</script>', html)
    view = json.loads(payload[1])
    pairs = {p["key"]: p for p in view["pairs"]}
    assert pairs["codex/test-model/max"]["tier"] == "primary"
    assert pairs["swe_agent/test-model/max"]["tier"] == "secondary"
    assert pairs["swe_agent/test-model/max"]["dashed"]
    assert pairs["swe_agent/test-model/max"]["slot"] == pairs["codex/test-model/max"]["slot"]
    panel = view["panels"][0]
    assert panel["pairs"]["codex/test-model/max"]["n"] == 3
    validations = panel["pairs"]["codex/test-model/max"]["validations"]
    assert validations["attempts"] == 4 and validations["attempts_per_run"] == 4 / 3
    assert validations["improvements"] == 3 and validations["improvement_fraction"] == 3 / 4
    assert validations["by_decile"][1] == {"improvements": 3, "attempts": 3, "runs": 3}
    assert validations["by_decile"][2] == {"improvements": 0, "attempts": 1, "runs": 1}
    assert validations["by_decile"][3] == {"improvements": 0, "attempts": 0, "runs": 0}
    assert panel["pairs"]["codex/test-model/max"]["recovered"] == 1
    assert panel["pairs"]["codex/unpriced-model/max"]["curves"]["u"]["rows"] is None
    assert "Missing API rate" in panel["pairs"]["codex/unpriced-model/max"]["curves"]["u"]["reason"]
    assert [r["agent_name"] for r in panel["harness"][0]["rows"]] == ["Codex", "SWE-agent"]
    run = view["runs"]["one"]
    assert sum(run["category_usd"].values()) == pytest.approx(run["usd"])
    assert sum(run["priced_tokens"].values()) == run["tokens"]
    assert view["runs"]["unpriced"]["category_usd"] is None
    assert run["breakdown"] == {"input": 100, "cached_input": 0, "output": 0, "reasoning": 0}
    assert run["milestones"] == 1 and run["points"][0][3] == 10
    assert run["segments"][0]["audit"].endswith("one/exports/audit.html")
    assert view["runs"]["recovered"]["segments"][0]["audit"] is None
    summary = (output / "summary.csv").read_text()
    assert "mean_output_tokens" in summary and "recovered_evaluations" in summary
    assert "primary" in summary and "secondary" in summary
    comparison = data["panels"][0]["harness_comparisons"][0]
    assert [h["maximum_scores"]["mean"] for h in comparison["harnesses"]] == [20, 15]
    assert before == {str(p): digest(p) for p in base.rglob("*") if p.is_file()}
    # Regenerating a former multi-panel directory removes stale generated
    # figures, keeps unrelated files, and reproduces the same derived data.
    previous = json.loads((output / "comparison.json").read_text())
    previous["panels"].append({"figures": {"time": "figures/gtoc12-2-time.png"}})
    previous["evaluations"].append({"evaluation_id": "obsolete"})
    stale = [
        output / "figures/gtoc12-2-time.png",
        output / "figures/gtoc12-2-time.svg",
        output / "evaluations/obsolete.json",
    ]
    for path in stale:
        path.parent.mkdir(exist_ok=True)
        path.write_text("Obsolete generated artifact")
    notes = output / "operator-notes.txt"
    notes.write_text("Keep this file")
    write_json(output / "comparison.json", previous)
    repeated = subprocess.run(worker.args, env=env, capture_output=True, text=True, timeout=60)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    regenerated = json.loads((output / "comparison.json").read_text())
    assert {k: v for k, v in regenerated.items() if k != "created_at_utc"} == {
        k: v for k, v in data.items() if k != "created_at_utc"
    }
    assert not any(path.exists() for path in stale) and notes.read_text() == "Keep this file"
    assert before == {str(p): digest(p) for p in base.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="outside original"):
        export_comparison(base, base / "one/exports/comparison", prices, minimum_seconds=1)


@pytest.mark.parametrize("recorded_model", ["light-model", "light-model-xhigh"])
def test_report_configuration_omits_models_without_touching_their_runs(tmp_path, recorded_model):
    fixture_run(tmp_path, "kept", 10)
    dropped = fixture_run(tmp_path, "dropped", 99, model=recorded_model)
    before = {p.name: digest(p) for p in dropped.iterdir() if p.is_file()}
    config = tmp_path / "report.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "primary_agents": ["codex"],
                "excluded_models": {"light-model": "Not relevant"},
            }
        )
    )
    report = build_comparison(
        tmp_path, catalog(), minimum_seconds=1, report_config=load_report_config(config)
    )
    assert [e["evaluation_id"] for e in report["evaluations"]] == ["kept"]
    assert [g["model"] for g in report["panels"][0]["groups"]] == ["test-model"]
    excluded = [e for e in report["excluded"] if e["reason"] == "excluded_by_report_configuration"]
    assert excluded == [
        {
            "root_run_id": "dropped",
            "reason": "excluded_by_report_configuration",
            "detail": "Not relevant",
            "model": recorded_model,
        }
    ]
    assert before == {p.name: digest(p) for p in dropped.iterdir() if p.is_file()}
    config.write_text(yaml.safe_dump({"schema_version": 1, "excluded_models": ["light-model"]}))
    with pytest.raises(ValueError, match="excluded_models"):
        load_report_config(config)


def test_provider_interruption_is_reinstated_once_after_completed_continuation(tmp_path):
    root = fixture_run(tmp_path, "pending", 0, elapsed=40, stop="provider_unavailable")
    fixture_run(tmp_path, "finished-zero", 0)
    config = load_report_config() | {"awaiting_continuation": {"pending": "HTTP 529"}}
    before = build_comparison(tmp_path, catalog(), minimum_seconds=1, report_config=config)
    assert [e["evaluation_id"] for e in before["evaluations"]] == ["finished-zero"]
    assert any(e.get("root_run_id") == "pending" for e in before["excluded"])
    fixture_run(
        tmp_path,
        "restored",
        15,
        wall=60,
        elapsed=60,
        parent=root,
        prior_seconds=40,
        prior_tokens=100,
        stop="time_limit",
    )
    after = build_comparison(tmp_path, catalog(), minimum_seconds=1, report_config=config)
    trials = {e["evaluation_id"]: e for e in after["evaluations"]}
    assert set(trials) == {"finished-zero", "pending"}
    assert trials["pending"]["best_score"] == 15
    assert trials["pending"]["observed_seconds"] == 100
    assert not any(e.get("root_run_id") == "pending" for e in after["excluded"])


def test_token_breakdown_keeps_cache_and_reasoning_as_subsets(tmp_path):
    run = fixture_run(tmp_path, "one", 10, tokens=1000)
    store = RunStore(run)
    store.event(
        "model_request_finished",
        elapsed_seconds=6,
        request_id="request2",
        usage={
            "input_tokens": 500,
            "output_tokens": 300,
            "cached_input_tokens": 400,
            "reasoning_tokens": 120,
            "quality": "reported",
            "raw": {},
        },
    )
    # Native Claude: a later update of the same response repeats its cache reads
    # with no new input; only the first observation adds them.
    native = {"source": "official_claude_cli", "accounting_schema": 2, "scope": "response"}
    for elapsed, incoming, outgoing in [(7, 500, 0), (8, 0, 50)]:
        store.event(
            "model_request_finished",
            elapsed_seconds=elapsed,
            request_id="request3",
            usage=native
            | {
                "input_tokens": incoming,
                "output_tokens": outgoing,
                "cached_input_tokens": 400,
                "quality": "reported",
                "raw": {"input_tokens": 100, "cache_read_input_tokens": 400, "output_tokens": 50},
            },
        )
    summary = json.loads((run / "summary.json").read_text())
    write_json(run / "summary.json", summary | {"known_tokens": 2350})
    evaluation = build_comparison(tmp_path, catalog(), minimum_seconds=1)["evaluations"][0]
    assert evaluation["known_tokens"] == 2350
    assert evaluation["token_breakdown"] == {
        "input": 2000,
        "cached_input": 800,
        "output": 350,
        "reasoning": 120,
        "unclassified_output": 50,
    }


def disqualify(base, run):
    write_json(
        base / "disqualified-runs.json",
        {
            "schema_version": 1,
            "runs": {
                run.name: {
                    "reason": "The container CLI was unreadable to UID1000 from launch",
                    "manifest_sha256": digest(run / "manifest.json"),
                    "summary_sha256": digest(run / "summary.json"),
                }
            },
        },
    )


def test_discover_includes_archived_runs_but_not_setup_attempts(tmp_path):
    from gtoc_bench.comparison import discover

    archived = fixture_run(tmp_path / "collection" / "archive" / "runs", "archived", 10)
    fixture_run(tmp_path / "collection" / "archive" / "setup-attempts", "setup", 20)
    headers, _, _ = discover(tmp_path)
    assert set(headers) == {archived.name}


def test_disqualification_removes_all_copies_and_their_continuations(tmp_path):
    from gtoc_bench.comparison import discover

    fixture_run(tmp_path, "kept", 10)
    bad = fixture_run(tmp_path, "bad", 100)
    child = fixture_run(tmp_path, "tainted-child", 200, parent=bad)
    fixture_run(tmp_path, "tainted-grandchild", 300, parent=child)
    shutil.copytree(bad, tmp_path / "another-copy")
    original = (bad / "summary.json").read_bytes()
    disqualify(tmp_path, bad)
    headers, excluded, _ = discover(tmp_path)
    assert set(headers) == {"kept"}
    assert sum(e["reason"] == "disqualified_infrastructure" for e in excluded) == 2
    assert {e["run_id"] for e in excluded if e["reason"] == "depends_on_disqualified_run"} == {
        "tainted-child",
        "tainted-grandchild",
    }
    assert (bad / "summary.json").read_bytes() == original
    comparison = build_comparison(tmp_path, catalog(), minimum_seconds=0)
    assert [e["evaluation_id"] for e in comparison["evaluations"]] == ["kept"]


def test_replay_from_valid_checkpoint_does_not_inherit_the_discarded_branch(tmp_path):
    root = fixture_run(
        tmp_path, "valid-prefix", 10, elapsed=40, wall=100, tokens=40, stop="infrastructure_failure"
    )
    bad = fixture_run(
        tmp_path,
        "bad-segment",
        999,
        elapsed=60,
        wall=60,
        tokens=999,
        parent=root,
        prior_seconds=40,
        prior_tokens=40,
    )
    good = fixture_run(
        tmp_path,
        "replay",
        20,
        elapsed=60,
        wall=60,
        tokens=60,
        parent=root,
        prior_seconds=40,
        prior_tokens=40,
    )
    disqualify(tmp_path, bad)
    result = build_comparison(tmp_path, catalog(), minimum_seconds=0)
    (evaluation,) = result["evaluations"]
    assert [s["run_id"] for s in evaluation["segments"]] == [root.name, good.name]
    assert evaluation["best_score"] == 20
    assert evaluation["known_tokens"] == 100


def test_disqualification_rejects_a_changed_manifest_or_summary(tmp_path):
    from gtoc_bench.comparison import discover

    bad = fixture_run(tmp_path, "bad", 100)
    disqualify(tmp_path, bad)
    summary = json.loads((bad / "summary.json").read_text())
    summary["known_tokens"] = 999
    write_json(bad / "summary.json", summary)
    with pytest.raises(ValueError, match="Disqualified run metadata changed"):
        discover(tmp_path)


@pytest.mark.parametrize("feedback_status", ["valid", "invalid", "unverified"])
def test_protected_validator_failure_without_feedback_is_automatically_discarded(
    tmp_path, feedback_status
):
    from gtoc_bench.comparison import discover

    bad = fixture_run(tmp_path, "validator-broken", None, stop="infrastructure_failure")
    events = list(read_events(bad / "events.jsonl"))
    events[-1]["verdict"]["status"] = "validator_error"
    (bad / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    RunStore(bad).event("validator_failure", diagnostics=["Native process aborted"])
    headers, excluded, _ = discover(tmp_path)
    assert not headers and excluded[0]["reason"] == "disqualified_infrastructure"
    # A bounded numerical verification is feedback too; a native crash is not.
    RunStore(bad).event(
        "validation_late_verdict", verdict={"status": feedback_status, "score": None}
    )
    assert "validator-broken" in discover(tmp_path)[0]
