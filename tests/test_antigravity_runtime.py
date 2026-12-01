"""SDK stream fault injection without installing the SDK or spending model quota."""

import asyncio
from types import SimpleNamespace

import pytest

from gtoc_bench.antigravity_runtime import (
    RECOVERY_LIMIT,
    RECOVERY_PROMPT,
    AgentRuntimeInterrupted,
    bounded_agent,
    run_agent,
    run_session,
)


def step(index, *, final=False, source="MODEL", status="DONE", error="", depth=0):
    return SimpleNamespace(
        id=f"session:{index}",
        step_index=index,
        source=source,
        target="TARGET_USER" if final else "TARGET_ENVIRONMENT",
        status=status,
        type="TEXT_RESPONSE",
        depth=depth,
        is_complete_response=final,
        error=error,
        content="Public message",
        content_delta="Public message" if final else "",
    )


class Agent:
    conversation_id = "same-session"

    def __init__(self, turns):
        self.turns = iter(turns)
        self.prompts = []
        self.conversation = self

    async def chat(self, prompt):
        self.prompts.append(prompt)
        self.steps, reason = next(self.turns)
        return SimpleNamespace(stop_reason=reason)

    async def receive_steps(self):
        for event in self.steps:
            if isinstance(event, Exception):
                raise event
            yield event


def test_normal_finish_and_late_task_update_never_reprompt():
    agent = Agent([([step(2, final=True), step(1)], "UNSPECIFIED")])
    events = []
    asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original"]
    assert events[-1] == {"type": "session.completed", "conversation_id": "same-session"}
    assert not any(e["type"] == "session.recovery_requested" for e in events)


def test_missing_final_response_recovers_in_same_session_and_records_prompt():
    agent = Agent(
        [
            ([step(1), step(2, source="SYSTEM")], "UNSPECIFIED"),
            ([step(3, final=True)], "UNSPECIFIED"),
        ]
    )
    events = []
    asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original", RECOVERY_PROMPT]
    recoveries = [e for e in events if e["type"] == "session.recovery_requested"]
    assert len(recoveries) == 1
    assert recoveries[0]["conversation_id"] == "same-session"
    assert recoveries[0]["prompt"] == RECOVERY_PROMPT
    assert events[-1]["type"] == "session.completed"


def test_repeated_incomplete_turns_are_bounded_and_never_successful():
    agent = Agent([([step(index)], "UNSPECIFIED") for index in range(1, RECOVERY_LIMIT + 2)])
    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_session(agent, "original", events.append))
    assert len(agent.prompts) == RECOVERY_LIMIT + 1
    assert events[-1]["type"] == "session.interrupted"
    assert not any(e["type"] == "session.completed" for e in events)


@pytest.mark.parametrize("reason", ["QUOTA_EXHAUSTED", "MAX_MODEL_CALLS_EXCEEDED"])
def test_sdk_limit_or_quota_is_reported_without_retry(reason):
    agent = Agent([([step(1)], reason)])
    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original"]
    assert events[-1]["sdk_stop_reason"] == reason


def test_fatal_system_error_is_not_a_success_or_an_automatic_recovery():
    agent = Agent(
        [
            (
                [
                    step(1, final=True),
                    step(2, source="SYSTEM", status="ERROR", error="backend failed"),
                ],
                "UNSPECIFIED",
            )
        ]
    )
    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original"]
    assert events[-2]["system_error"] == "backend failed"


def test_partial_stream_error_is_recorded_and_propagated_without_replay():
    agent = Agent([([step(1), RuntimeError("stream broke")], "UNSPECIFIED")])
    events = []
    with pytest.raises(RuntimeError, match="stream broke"):
        asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original"]
    assert events[-1]["type"] == "session.error"


def test_native_stop_hook_fatal_error_prevents_a_spurious_retry():
    report = {}

    class HookAgent(Agent):
        async def receive_steps(self):
            yield step(1)
            report.update(stop_reason="UNSPECIFIED", error_message="native fatal error")

    agent = HookAgent([([], "UNSPECIFIED")])
    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_session(agent, "original", events.append, report))
    assert agent.prompts == ["original"]
    assert events[-2]["system_error"] == "native fatal error"


def test_old_final_and_nested_response_do_not_hide_incomplete_root_turn():
    agent = Agent(
        [([step(1, final=True), step(2), step(3, final=True, depth=1)], "QUOTA_EXHAUSTED")]
    )
    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_session(agent, "original", events.append))
    assert events[-2]["completed_response"] is False


def test_empty_recovery_does_not_send_another_unacknowledged_prompt():
    class ResetAgent(Agent):
        async def chat(self, prompt):
            response = await super().chat(prompt)
            if len(self.prompts) == 2:
                self.conversation_id = None  # SDK reset_for_turn, with no steps received.
            return response

    agent = ResetAgent([([step(1)], "UNSPECIFIED"), ([], "UNSPECIFIED")])
    events = []
    with pytest.raises(AgentRuntimeInterrupted, match="recovery_without_progress"):
        asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original", RECOVERY_PROMPT]
    assert events[-1]["conversation_id"] == "same-session"
    assert events[-1]["sdk_conversation_id"] is None


def test_late_native_work_is_drained_without_injecting_a_recovery(monkeypatch):
    monkeypatch.setattr("gtoc_bench.antigravity_runtime.QUIESCENCE_SECONDS", 0)

    class LateAgent(Agent):
        is_idle = True
        reads = 0

        async def receive_steps(self):
            self.reads += 1
            if self.reads == 1:
                yield step(1)
            else:
                yield step(2, final=True)

    agent = LateAgent([([], "UNSPECIFIED")])
    events = []
    asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original"]
    assert events[-1]["type"] == "session.completed"
    assert any(e.get("phase") == "settle" for e in events)


def test_temporary_sdk_id_reset_keeps_the_confirmed_session():
    class ResetAgent(Agent):
        async def chat(self, prompt):
            response = await super().chat(prompt)
            self.conversation_id = None
            return response

        async def receive_steps(self):
            self.conversation_id = "same-session"
            async for item in super().receive_steps():
                yield item

    agent = ResetAgent([([step(1)], "UNSPECIFIED"), ([step(2, final=True)], "UNSPECIFIED")])
    events = []
    asyncio.run(run_session(agent, "original", events.append))
    assert agent.prompts == ["original", RECOVERY_PROMPT]
    assert events[-1] == {"type": "session.completed", "conversation_id": "same-session"}


@pytest.mark.parametrize("stalled_phase", ["send", "first_step"])
def test_stalled_recovery_has_a_phase_deadline_and_no_extra_replay(stalled_phase):
    class StalledAgent(Agent):
        cancelled = False

        async def chat(self, prompt):
            if self.prompts and stalled_phase == "send":
                self.prompts.append(prompt)
                try:
                    await asyncio.Event().wait()
                finally:
                    self.cancelled = True
            return await super().chat(prompt)

        async def receive_steps(self):
            if len(self.prompts) > 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    self.cancelled = True
            async for item in super().receive_steps():
                yield item

    agent = StalledAgent([([step(1)], "UNSPECIFIED"), ([], "UNSPECIFIED")])
    events = []
    with pytest.raises(AgentRuntimeInterrupted, match=stalled_phase):
        asyncio.run(run_session(agent, "original", events.append, phase_timeout=0.01))
    assert agent.prompts == ["original", RECOVERY_PROMPT]
    assert agent.cancelled
    assert any(
        e["type"] == "session.phase" and e["phase"] == stalled_phase and e["state"] == "timeout"
        for e in events
    )
    assert events[-1]["type"] == "session.interrupted"


def test_late_old_steps_do_not_reset_recovery_deadline():
    class StaleAgent(Agent):
        async def receive_steps(self):
            if len(self.prompts) > 1:
                while True:
                    yield step(0)
                    await asyncio.sleep(0.005)
            async for item in super().receive_steps():
                yield item

    agent = StaleAgent([([step(5)], "UNSPECIFIED"), ([], "UNSPECIFIED")])
    events = []
    with pytest.raises(AgentRuntimeInterrupted, match="first_step"):
        asyncio.run(run_session(agent, "original", events.append, phase_timeout=0.01))
    assert len(agent.prompts) == 2


def test_long_tool_after_real_progress_is_not_subject_to_handshake_deadline():
    class WorkingAgent(Agent):
        async def receive_steps(self):
            if len(self.prompts) > 1:
                yield step(2)
                await asyncio.sleep(0.05)
                yield step(3, final=True)
            else:
                yield step(1)

    agent = WorkingAgent([([], "UNSPECIFIED")] * 2)
    events = []
    asyncio.run(run_session(agent, "original", events.append, phase_timeout=0.01))
    assert events[-1]["type"] == "session.completed"


@pytest.mark.parametrize("healthy_state", ["provider_pause", "inference"])
def test_phase_guard_preserves_provider_pauses_and_slow_inference(healthy_state):
    class WorkingAgent(Agent):
        async def receive_steps(self):
            await asyncio.sleep(0.05)
            yield step(1, final=True)

    async def status():
        return {
            "elapsed_seconds": 0
            if healthy_state == "provider_pause"
            else asyncio.get_running_loop().time(),
            "requests_in_flight": int(healthy_state == "inference"),
        }

    events = []
    agent = WorkingAgent([([], "UNSPECIFIED")])
    asyncio.run(run_session(agent, "original", events.append, phase_timeout=0.01, observe=status))
    assert events[-1]["type"] == "session.completed"
    assert not any(e.get("state") == "timeout" for e in events)


def test_recovery_must_not_start_a_different_conversation():
    class ChangedAgent(Agent):
        async def receive_steps(self):
            if len(self.prompts) > 1:
                self.conversation_id = "another-session"
            async for item in super().receive_steps():
                yield item

    agent = ChangedAgent([([step(1)], "UNSPECIFIED"), ([step(2, final=True)], "UNSPECIFIED")])
    with pytest.raises(AgentRuntimeInterrupted, match="conversation_changed"):
        asyncio.run(run_session(agent, "original", lambda event: None))
    assert len(agent.prompts) == 2


def test_controller_cutoff_remains_authoritative_during_sdk_wait():
    class StalledAgent(Agent):
        async def chat(self, prompt):
            self.prompts.append(prompt)
            await asyncio.Event().wait()

    async def status():
        return {"elapsed_seconds": 1, "stop_reason": "token_limit"}

    agent = StalledAgent([])
    with pytest.raises(AgentRuntimeInterrupted, match="Controller stopped"):
        asyncio.run(
            run_session(agent, "original", lambda event: None, observe=status, phase_timeout=0.01)
        )
    assert agent.prompts == ["original"]


def test_transient_status_read_failure_does_not_abort_a_healthy_phase():
    class WorkingAgent(Agent):
        async def receive_steps(self):
            await asyncio.sleep(0.075)
            yield step(1, final=True)

    calls = 0

    async def status():
        nonlocal calls
        calls += 1
        if calls <= 4:
            raise OSError("Temporary local status failure")
        return {"elapsed_seconds": 0}

    events = []
    asyncio.run(
        run_session(
            WorkingAgent([([], "UNSPECIFIED")]),
            "original",
            events.append,
            observe=status,
            phase_timeout=0.01,
        )
    )
    assert calls >= 4 and events[-1]["type"] == "session.completed"


def test_unavailable_status_clock_is_classified_and_bounded(monkeypatch):
    monkeypatch.setattr("gtoc_bench.antigravity_runtime.CLOCK_UNAVAILABLE_SECONDS", 0.03)
    class StalledAgent(Agent):
        async def chat(self, prompt):
            await asyncio.Event().wait()

    async def status():
        raise OSError("Controller unavailable")

    events = []
    with pytest.raises(AgentRuntimeInterrupted, match="clock unavailable"):
        asyncio.run(
            run_session(
                StalledAgent([]), "original", events.append, observe=status, phase_timeout=0.01
            )
        )
    failures = [e for e in events if e.get("state") == "clock_error"]
    assert len(failures) >= 3 and failures[-1]["unavailable_seconds"] >= 0.03


@pytest.mark.parametrize("stalled_phase", ["startup", "close"])
def test_sdk_lifecycle_is_bounded(stalled_phase):
    class Context:
        closed = False

        async def __aenter__(self):
            if stalled_phase == "startup":
                await asyncio.Event().wait()
            return self

        async def __aexit__(self, *args):
            self.closed = True
            if stalled_phase == "close":
                await asyncio.Event().wait()

    async def run():
        async with bounded_agent(context, events.append, timeout=0.01, close_timeout=0.01):
            pass

    context, events = Context(), []
    with pytest.raises(AgentRuntimeInterrupted, match=stalled_phase):
        asyncio.run(run())
    assert context.closed


class ConnectionClosedOK(RuntimeError):
    """Fault injection matching the official WebSocket exception classification."""


class ContextAgent(Agent):
    history = []
    closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


def test_failed_transport_reopens_same_session_only_after_closing_old_instance():
    agents, requested = [], []

    def factory(session_id):
        assert not agents or agents[-1].closed
        requested.append(session_id)
        turns = (
            [([step(1), ConnectionClosedOK("native EOF")], "UNSPECIFIED")]
            if not agents
            else [([step(2, final=True)], "UNSPECIFIED")]
        )
        agent = ContextAgent(turns)
        agents.append(agent)
        return agent

    events = []
    asyncio.run(run_agent(factory, "original", events.append))
    assert requested == [None, "same-session"]
    assert agents[0].prompts == ["original"] and agents[1].prompts == [RECOVERY_PROMPT]
    assert sum(e.get("mode") == "connection" for e in events) == 1
    assert any(e["type"] == "session.completed" for e in events)


def test_connection_and_prompt_recoveries_share_one_limit():
    agents = []

    def factory(session_id):
        turns = (
            [
                ([step(1)], "UNSPECIFIED"),
                ([step(2), ConnectionClosedOK("native EOF")], "UNSPECIFIED"),
            ]
            if not agents
            else [([step(3), ConnectionClosedOK("again")], "UNSPECIFIED")]
        )
        agent = ContextAgent(turns)
        agents.append(agent)
        return agent

    events = []
    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_agent(factory, "original", events.append))
    recovery = [e for e in events if e["type"] == "session.recovery_requested"]
    assert [e["attempt"] for e in recovery] == [1, 2]
    assert len(agents) == 2 and sum(len(a.prompts) for a in agents) == 3


def test_global_cutoff_prevents_connection_recovery():
    agents = []

    def factory(session_id):
        agent = ContextAgent([([step(1), ConnectionClosedOK("native EOF")], "UNSPECIFIED")])
        agents.append(agent)
        return agent

    async def status():
        return {"elapsed_seconds": 1, "stop_reason": "token_limit"}

    with pytest.raises(AgentRuntimeInterrupted):
        asyncio.run(run_agent(factory, "original", lambda event: None, observe=status))
    assert len(agents) == 1
