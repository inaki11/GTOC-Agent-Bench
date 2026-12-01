import hashlib
import json

import pytest

from gtoc_bench.activity_timing import agent_marks
from gtoc_bench.audit import AgentTrace
from gtoc_bench.budget import Budget
from gtoc_bench.comparison_activity import SegmentActivity, summarize_activity, validation_counts
from gtoc_bench.comparison_view import benchmark_indices
from gtoc_bench.gateway import UsageTracker
from gtoc_bench.storage import RunStore, read_events


def test_compact_copy_uses_only_sealed_supplementary_timing_once(tmp_path):
    slim, full = tmp_path / "compact", tmp_path / "full"
    slim.mkdir()
    (full / "agent").mkdir(parents=True)
    trace = full / "agent/transcript.jsonl"
    row = {
        "elapsed_seconds": 8,
        "native_event": {
            "type": "assistant",
            "uuid": "a",
            "thinking_duration_ms": 3000,
        },
    }
    trace.write_text(json.dumps(row) + "\n" + '{"partial"')
    seal = {"files": {"agent/transcript.jsonl": hashlib.sha256(trace.read_bytes()).hexdigest()}}
    (slim / "integrity.json").write_text(json.dumps(seal))
    segment = SegmentActivity(slim, [full, full]).finish(slim)
    assert segment.spans == [("thinking", 5, 8)]
    assert segment.artifact_copies == {str(full)}
    trace.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError, match="disagrees with its seal"):
        SegmentActivity(slim, [full]).finish(slim)


@pytest.mark.parametrize(
    ("agent", "events"),
    [
        (
            "swe_agent",
            [{"type": "gtoc.command", "id": "c", "phase": p} for p in ("started", "completed")],
        ),
        (
            "openhands",
            [
                {"kind": k, "tool_name": "terminal", "tool_call_id": "c"}
                for k in ("ActionEvent", "ObservationEvent")
            ],
        ),
    ],
)
def test_compact_agent_trace_retains_only_timing_and_pairs_calls(tmp_path, agent, events):
    store, budget = RunStore(tmp_path), Budget(60)
    trace = AgentTrace(store, budget, agent)
    for t, event in zip((2, 6), events):
        store.clock = lambda: t
        trace.feed("stdout", json.dumps(event | {"body": "not for timeline"}).encode() + b"\n")
    trace.close()
    segment = SegmentActivity()
    for record in read_events(tmp_path / "events.jsonl"):
        assert "not for timeline" not in str(record)
        segment.event(record)
    assert segment.finish(tmp_path).spans == [("command", 2, 6)]


def test_observed_wall_time_overlap_deciles_and_continuation(tmp_path):
    a = SegmentActivity()
    a.spans = [
        ("model", 2, 12),
        ("thinking", 4, 10),
        ("command", 6, 14),
        ("command", 7, 8),
        ("validator", 11, 15),
    ]
    a.receipts = {"one": 9}
    b = SegmentActivity()
    b.spans = [("thinking", 0, 2), ("command", 3, 8)]
    b.receipts = {"two": 3}
    result = summarize_activity([(a, 15), (b, 5)], 20)
    assert result["exclusive_seconds"] == {
        "thinking": 4,
        "model_other": 2,
        "thinking_overlap": 4,
        "model_overlap": 2,
        "command": 2,
        "validator": 3,
        "unobserved": 3,
    }
    assert result["thinking_execution_overlap_seconds"] == 4
    assert result["trend"][4]["thinking_per_validation"] == {"n": 1, "median_seconds": 5}
    assert result["trend"][9]["thinking_per_validation"] == {"n": 1, "median_seconds": 3}
    assert result["trend"][4]["submission_interval"] == {"n": 1, "median_seconds": 9}
    assert result["trend"][9]["submission_interval"] == {"n": 1, "median_seconds": 9}
    assert result["trend"][9]["command"]["n"] == 0  # cut by the deadline
    assert result["measured_seconds"]["command"] == 10


def test_submission_intervals_include_simultaneous_receipts_without_thinking_telemetry():
    segment = SegmentActivity()
    segment.receipts = {"last": 18, "first": 1, "same_time": 1}
    trend = summarize_activity([(segment, 20)], 20)["trend"]
    assert trend[0]["submission_interval"] == {"n": 2, "median_seconds": 0.5}
    assert trend[9]["submission_interval"] == {"n": 1, "median_seconds": 17}
    assert all(bucket["thinking_per_validation"]["n"] == 0 for bucket in trend)


def test_count_admissions_once_and_keep_missing_verdict_in_denominator(tmp_path):
    a = SegmentActivity()
    for kind in ("submission_accepted", "validation_requested"):
        a.event({"type": kind, "elapsed_seconds": 1, "submission_id": "a"})
    for status in ("validator_error", "valid"):
        a.event(
            {
                "type": "submission_evaluated",
                "elapsed_seconds": 3,
                "submission_id": "a",
                "verdict": {"received_elapsed_seconds": 1, "status": status},
            }
        )
    a.event({"type": "submission_accepted", "elapsed_seconds": 4, "submission_id": "b"})
    a.event(
        {
            "type": "validation_phase",
            "elapsed_seconds": 0,
            "submission_id": "control",
            "phase": "started",
            "preflight": True,
        }
    )
    a.finish(tmp_path)
    assert validation_counts(len(a.receipts), {"valid": 1}, 1) == {
        "attempts": 2,
        "valid": 1,
        "valid_fraction": 0.5,
        "without_verdict": 1,
        "improvements": 1,
        "improvement_fraction": 0.5,
    }
    empty = validation_counts(0, {}, 0)
    assert empty["valid_fraction"] is None and empty["improvement_fraction"] is None
    result = summarize_activity([(a, 10)], 100)
    assert result["trend"][1]["thinking"]["median_seconds"] is None
    assert result["exclusive_seconds"]["unobserved"] == 8


def test_markers_exclude_batched_native_codex_and_unrelated_tools(tmp_path):
    assert not list(agent_marks({}, {"kind": "reasoning", "id": "r", "phase": "started"}))
    event = {"type": "assistant", "uuid": "one", "thinking_duration_ms": 3500}
    (mark,) = agent_marks(event, {})
    a = SegmentActivity()
    for t in (5, 6):
        a.event({"type": "agent_activity", "elapsed_seconds": t, "timing_marks": [mark]})
    a.provider(tmp_path, {"reasoning_intervals": [[1, 5]]})
    a.finish(tmp_path)
    assert a.spans == [("thinking", 1.5, 5)]
    assert not list(
        agent_marks(
            {"item": {"tool": "view_file"}},
            {"kind": "mcp_tool_call", "phase": "started", "id": "t"},
        )
    )


def test_stream_timing_in_gateway_and_legacy_artifact_agree(tmp_path):
    now = 1
    tracker = UsageTracker("responses", lambda: now)
    rows = []
    for phase, seconds in (("added", 1), ("done", 8)):
        frame = (
            "data: "
            + json.dumps(
                {"type": "response.output_item." + phase, "item": {"type": "reasoning", "id": "r"}}
            )
            + "\n\n"
        )
        now = seconds
        for chunk in (frame[:12], frame[12:]):
            tracker.feed(chunk.encode())
            rows.append({"elapsed_seconds": now, "data": chunk})
    (tmp_path / "response.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    a = SegmentActivity()
    a.provider(tmp_path, {})
    assert tracker.reasoning_intervals == [(1, 8)]
    assert a.finish(tmp_path).spans == [("thinking", 1, 8)]


def test_index_uses_official_winners_and_tracks_coverage_and_internal_scores():
    def panel(name, hours, winner, data, token_limit=None):
        return {
            "id": name,
            "label": name,
            "wall_hours": hours,
            "token_limit": token_limit,
            "history": {
                "available": winner is not None,
                "teams": [] if winner is None else [{"rank": 1, "score": winner}],
            },
            "pairs": {key: {"mean": score, "n": count} for key, (score, count) in data.items()},
        }

    pairs = [
        {"key": k, "tier": "primary" if k != "secondary" else "secondary"}
        for k in ("a", "b", "c", "secondary")
    ]
    indices = benchmark_indices(
        [
            panel("I", 8, 8, {"a": (4, 5), "b": (2, 6), "c": (1, 1), "secondary": (100, 10)}),
            panel("II", 8, 5, {"a": (5, 1), "b": (10, 5)}),
            panel("I short", 1, 8, {"a": (10, 1)}),
            panel("missing", 8, None, {"a": (4, 5)}, token_limit=50),
            panel("zero", 8, 0, {"a": (4, 5)}, token_limit=50),
        ],
        pairs,
    )
    rows = {r["key"]: r for r in indices[0]["rows"]}
    assert indices[0]["reference_kind"] == "official_historical_winner"
    assert indices[0]["references"] == {"I": 8, "II": 5}
    assert indices[0]["agent_references"] == {"I": 4, "II": 10}
    assert set(rows) == {"a", "b", "c"}
    assert rows["a"]["parts"] == [50, 100]
    assert rows["a"]["score"] == 75 and rows["a"]["provisional"]
    assert rows["a"]["sample_sizes"] == [5, 1]
    assert rows["b"]["parts"] == [25, 200]
    assert rows["b"]["score"] == 112.5 and not rows["b"]["provisional"]
    assert rows["a"]["agent_score"] == rows["b"]["agent_score"] == 75
    assert rows["c"]["parts"] == [12.5, None] and rows["c"]["score"] is None
    assert rows["c"]["sample_sizes"] == [1, 0]
    assert indices[1]["rows"][0]["score"] == 125
    assert indices[2]["references"] == {"missing": None, "zero": 0}
    assert indices[2]["rows"][0]["score"] is None
    assert indices[2]["rows"][0]["agent_score"] == 100
