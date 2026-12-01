import json

import pytest

from gtoc_bench.antigravity_native import AgyUsage
from gtoc_bench.budget import Budget
from gtoc_bench.continuation import native_antigravity_checkpoint
from gtoc_bench.storage import RunStore, read_events


def test_official_checkpoint_uses_the_audited_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    conversations = tmp_path / ".gemini/antigravity-cli/conversations"
    conversations.mkdir(parents=True)
    conversation = "d4a7562b-7ca0-4823-92d4-fb5314f69be6"
    database = conversations / f"{conversation}.db"
    database.write_bytes(b"SQLite format 3\x00")
    agent = tmp_path / "run/agent"
    agent.mkdir(parents=True)
    event = {"native_event": {"event": "step_update", "step_update": {
        "conversation_id": conversation,
    }}}
    (agent / "transcript.jsonl").write_text(json.dumps(event) + "\n")
    assert native_antigravity_checkpoint(agent.parent) == {
        "session_id": conversation,
        "session_format": "antigravity-cli",
        "session_location": "official_cli_profile",
    }
    database.unlink()
    with pytest.raises(OSError):
        native_antigravity_checkpoint(agent.parent)


@pytest.mark.parametrize("final", [True, False])
def test_native_antigravity_keeps_step_usage_and_separate_cache(tmp_path, final):
    budget = Budget(10)
    budget.start()
    store = RunStore(tmp_path)
    usage = AgyUsage(budget, store)
    raw = {"input_tokens": 2398, "output_tokens": 119, "thinking_tokens": 67, "cache_read_tokens": 7973}
    step = {"event": "step_update", "step_update": {
        "state": "DONE", "step_index": 3, "conversation_id": "test", "usage": raw,
    }}
    usage.observe(step)
    usage.observe(step)
    if final:
        usage.observe({"event": "result", "result": {"status": "SUCCESS", "usage": raw}})
    usage.close()
    events = [event for event in read_events(store.events_path) if event["type"] == "model_request_finished"]
    assert len(events) == (1 if final else 2)
    assert events[0]["usage"]["input_tokens"] == 10371
    assert events[0]["usage"]["cached_input_tokens"] == 7973
    assert events[0]["usage"]["reasoning_tokens"] == 67
    assert budget.tokens == 10490
    assert budget.unknown_requests == (0 if final else 1)
