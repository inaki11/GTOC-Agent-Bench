"""Observe SDK turns and recover bounded premature idle transitions, not agent decisions."""

import asyncio
import json
import math
import sys
import time
import urllib.request
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass

RECOVERY_LIMIT = 2
PHASE_TIMEOUT_SECONDS = 60
CLOCK_UNAVAILABLE_SECONDS = 30
CLOSE_TIMEOUT_SECONDS = 10
QUIESCENCE_SECONDS = 0.5
RECOVERY_PROMPT = (
    "The SDK execution turn ended without a completed final response. Continue the current "
    "task in this same conversation. Use gtoc status --json for the remaining budget. "
    "Do not assume that background tasks completed; inspect their state as needed."
)
INTERRUPTED_EXIT_CODE = 75


class AgentRuntimeInterrupted(RuntimeError):
    def __init__(self, message, *, code="sdk_phase_failed", recoverable=False):
        super().__init__(message)
        self.code, self.recoverable = code, recoverable


@dataclass
class RecoveryState:
    session_id: str | None = None
    used: int = 0


def value(enum):
    return getattr(enum, "value", enum)


async def runtime_status():
    """Read the controller's active clock, which excludes confirmed freezer pauses."""

    def read():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8765/status", timeout=1) as response:
            body = response.read(65537)
        if len(body) > 65536:
            raise ValueError("Controller status exceeds the runtime clock limit")
        return json.loads(body)

    return await asyncio.to_thread(read)


async def phase(awaitable, name, emit, *, attempt=0, observe=None, timeout=PHASE_TIMEOUT_SECONDS):
    """Bound an SDK handshake, not model inference or a running scientific tool.

    A provider request already has its own host-side deadlines. Only time with
    no such request counts against this handshake guard. The controller clock
    also prevents a cgroup freeze from expiring a healthy SDK operation.
    """
    emit(
        {
            "type": "session.phase",
            "phase": name,
            "state": "started",
            "recovery_attempt": attempt,
            "timeout_seconds": timeout,
        }
    )
    task = asyncio.ensure_future(awaitable)
    previous, idle, clock_errors = None, 0.0, 0
    clock_failure_started = None
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=min(0.25, timeout))
            if done:
                result = task.result()
                emit(
                    {
                        "type": "session.phase",
                        "phase": name,
                        "state": "completed",
                        "recovery_attempt": attempt,
                    }
                )
                return result
            try:
                status = await observe() if observe else {"elapsed_seconds": time.monotonic()}
                now = status["elapsed_seconds"]
                if (
                    isinstance(now, bool)
                    or not isinstance(now, (int, float))
                    or not math.isfinite(now)
                ):
                    raise ValueError("Invalid controller active clock")
            except Exception as exc:
                clock_errors += 1
                tick = time.monotonic()
                if clock_failure_started is None:
                    clock_failure_started = tick
                unavailable_seconds = tick - clock_failure_started
                emit(
                    {
                        "type": "session.phase",
                        "phase": name,
                        "state": "clock_error",
                        "recovery_attempt": attempt,
                        "error_type": type(exc).__name__,
                        "consecutive_errors": clock_errors,
                        "unavailable_seconds": unavailable_seconds,
                    }
                )
                # Local status I/O can be slow while a restored conversation
                # is being archived. The host still enforces the run cutoff.
                if clock_errors < 3 or unavailable_seconds < CLOCK_UNAVAILABLE_SECONDS:
                    continue
                raise AgentRuntimeInterrupted(
                    f"Antigravity runtime clock unavailable during {name}"
                ) from exc
            clock_errors = 0
            clock_failure_started = None
            if status.get("stop_reason"):
                raise AgentRuntimeInterrupted(f"Controller stopped during SDK {name}")
            delta = 0 if previous is None else max(0, now - previous)
            previous = now if previous is None else max(previous, now)
            idle = 0 if status.get("requests_in_flight", 0) else idle + delta
            if idle >= timeout:
                emit(
                    {
                        "type": "session.phase",
                        "phase": name,
                        "state": "timeout",
                        "recovery_attempt": attempt,
                        "idle_active_seconds": idle,
                        "timeout_seconds": timeout,
                    }
                )
                raise AgentRuntimeInterrupted(
                    f"Antigravity SDK {name} made no progress for {timeout:g} active seconds",
                    code=f"sdk_{name}_timeout",
                    recoverable=name in {"send", "first_step", "settle"},
                )
    finally:
        if not task.done():
            task.cancel()
        # The pinned SDK awaits cancellable asyncio queues/events here. Drain
        # cancellation so no receiver remains alive when a recovery is attempted.
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def bounded_agent(
    agent, emit, *, observe=None, timeout=PHASE_TIMEOUT_SECONDS, close_timeout=CLOSE_TIMEOUT_SECONDS
):
    """Keep SDK startup/teardown from hiding a classified runtime interruption."""
    try:
        await phase(agent.__aenter__(), "startup", emit, observe=observe, timeout=timeout)
    except BaseException:
        # An interrupted __aenter__ may already have launched the native harness.
        try:
            await asyncio.wait_for(agent.__aexit__(*sys.exc_info()), timeout=close_timeout)
        except (Exception, asyncio.CancelledError):
            pass
        raise
    try:
        yield agent
    except BaseException as original:
        try:
            suppressed = await phase(
                agent.__aexit__(*sys.exc_info()), "close", emit, timeout=close_timeout
            )
        except Exception as cleanup:
            emit(
                {
                    "type": "session.cleanup_error",
                    "error_type": type(cleanup).__name__,
                    "message": str(cleanup),
                }
            )
            # SDK 0.1.23 raises this only AFTER reaping its crashed harness and
            # closing its transport. Keep the recoverable connection failure.
            if (
                isinstance(original, AgentRuntimeInterrupted)
                and original.recoverable
                and type(cleanup).__name__ == "AntigravityExecutionError"
                and str(cleanup).startswith("Harness process exited with code ")
            ):
                raise original from cleanup
            raise AgentRuntimeInterrupted(
                "Antigravity SDK cleanup failed", code="sdk_cleanup_failed"
            ) from cleanup
        if not suppressed:
            raise
    else:
        await phase(agent.__aexit__(None, None, None), "close", emit, timeout=close_timeout)


async def run_session(
    agent,
    prompt,
    emit,
    stop_report=None,
    *,
    observe=None,
    phase_timeout=PHASE_TIMEOUT_SECONDS,
    expected_session_id=None,
    recovery_state=None,
):
    """Keep the SDK's own loop; retry only idle turns lacking a completed response.

    The public step stream retains completion/error metadata that the text-only
    ChatResponse iterator discards. Never replay tool calls or restart a normal
    voluntary finish. All recovery messages pass through normal model accounting.
    """
    recovery_state = recovery_state or RecoveryState(expected_session_id or agent.conversation_id)
    session_id = recovery_state.session_id
    previous_index = -1
    while True:
        attempt = recovery_state.used
        if stop_report is not None:
            stop_report.clear()
        last_model_index = -1
        final_index = -1
        system_error = None
        last_step = None
        seen = set()
        progress = False

        def interrupted(reason):
            emit(
                {
                    "type": "session.interrupted",
                    "reason": reason,
                    "conversation_id": session_id,
                    "sdk_conversation_id": agent.conversation_id,
                    "recovery_attempt": attempt,
                }
            )
            raise AgentRuntimeInterrupted(
                f"Antigravity turn interrupted: {reason}",
                code=reason,
                recoverable=reason in {"recovery_without_progress", "stream_closed_while_busy"},
            )

        try:
            response = await phase(
                agent.chat(prompt),
                "send",
                emit,
                attempt=attempt,
                observe=observe,
                timeout=phase_timeout,
            )

            # chat() sends the message. Consume the public step stream directly,
            # with one reader, to retain terminal metadata and SYSTEM events.
            def record(step):
                nonlocal session_id, last_model_index, final_index, system_error, last_step
                identity = agent.conversation_id
                # The SDK clears its live ID in reset_for_turn(). Keep the
                # confirmed ID, and compare whenever the SDK reports one again.
                if identity:
                    if session_id and identity != session_id:
                        interrupted("conversation_changed")
                    session_id = identity
                    recovery_state.session_id = identity
                metadata = {
                    "id": step.id,
                    "index": step.step_index,
                    "source": value(step.source),
                    "target": value(step.target),
                    "status": value(step.status),
                    "step_type": value(step.type),
                    "depth": step.depth,
                    "is_complete_response": step.is_complete_response,
                    "error": step.error,
                    "http_code": getattr(step, "http_code", None),
                }
                if step.depth == 0 and value(step.source) == "MODEL":
                    last_model_index = max(last_model_index, step.step_index)
                    if (
                        step.is_complete_response
                        and value(step.status) == "DONE"
                        and value(step.target) == "TARGET_USER"
                    ):
                        final_index = max(final_index, step.step_index)
                if value(step.source) == "SYSTEM" and value(step.status) == "ERROR":
                    system_error = step.error or step.content[:16384]
                key = tuple(metadata.values())
                if key not in seen:
                    seen.add(key)
                    emit(
                        {
                            "type": "sdk.step",
                            **metadata,
                            "content": step.content[:16384],
                            "content_truncated": len(step.content) > 16384,
                        }
                    )
                if (
                    value(step.source) == "MODEL"
                    and value(step.target) == "TARGET_USER"
                    and step.content_delta
                ):
                    emit({"type": "text.delta", "text": step.content_delta})
                last_step = metadata

            async with aclosing(agent.conversation.receive_steps()) as stream:

                async def first_progress():
                    async for step in stream:
                        record(step)
                        if (
                            step.depth == 0
                            and step.step_index > previous_index
                            and value(step.source) in {"MODEL", "SYSTEM"}
                        ):
                            return True
                    return False

                progress = await phase(
                    first_progress(),
                    "first_step",
                    emit,
                    attempt=attempt,
                    observe=observe,
                    timeout=phase_timeout,
                )
                # Once the SDK starts real work, do not apply an inactivity
                # timeout to long native tools or to the rest of the turn.
                if progress:
                    async for step in stream:
                        record(step)
            # A late background-task IDLE update can close the SDK iterator
            # while its native loop is already starting another inference.
            # Do not race that work by immediately sending a recovery prompt:
            # first let the SDK publish/drain its next queued steps unchanged.
            if getattr(agent.conversation, "is_idle", None) is False:
                # The SDK's normal WebSocket EOF only queues a close sentinel.
                # send() would otherwise wait forever for an IDLE that cannot
                # arrive on that closed connection. Resume via a new instance.
                interrupted("stream_closed_while_busy")
            if (
                value(response.stop_reason) == "UNSPECIFIED"
                and not system_error
                and not (final_index >= 0 and final_index >= last_model_index)
                and isinstance(getattr(agent.conversation, "is_idle", None), bool)
            ):
                await asyncio.sleep(QUIESCENCE_SECONDS)
                high_water = last_model_index
                async with aclosing(agent.conversation.receive_steps()) as late:

                    async def late_progress():
                        async for step in late:
                            record(step)
                            if step.depth == 0 and step.step_index > high_water:
                                return True
                        return False

                    advanced = await phase(
                        late_progress(),
                        "settle",
                        emit,
                        attempt=attempt,
                        observe=observe,
                        timeout=phase_timeout,
                    )
                    progress = progress or advanced
                    if advanced:
                        async for step in late:
                            record(step)
            response_reason = value(response.stop_reason)
            reason = value((stop_report or {}).get("stop_reason", response_reason))
            system_error = (stop_report or {}).get("error_message") or system_error
        except AgentRuntimeInterrupted as exc:
            emit(
                {
                    "type": "session.interrupted",
                    "reason": exc.code,
                    "conversation_id": session_id,
                    "sdk_conversation_id": agent.conversation_id,
                    "recovery_attempt": attempt,
                    "message": str(exc),
                }
            )
            raise
        except Exception as exc:
            emit({"type": "session.error", "error_type": type(exc).__name__, "message": str(exc)})
            if type(exc).__name__ in {
                "ConnectionClosed",
                "ConnectionClosedOK",
                "ConnectionClosedError",
                "AntigravityConnectionError",
            }:
                interrupted("stream_closed_while_busy")
            raise
        completed = final_index >= 0 and final_index >= last_model_index and not system_error
        emit(
            {
                "type": "session.turn_ended",
                "sdk_stop_reason": reason,
                "response_sdk_stop_reason": response_reason,
                "completed_response": completed,
                "last_step": last_step,
                "system_error": system_error,
                "recovery_attempt": attempt,
                "new_step_observed": progress,
                "conversation_id": session_id,
                "sdk_conversation_id": agent.conversation_id,
            }
        )
        if reason == "UNSPECIFIED" and completed:
            emit({"type": "session.completed", "conversation_id": session_id})
            return
        if attempt and not progress:
            # An empty recovery is not an acknowledgement of the prompt. Sending
            # it again can reset the SDK's queue/identity and strand its receiver.
            interrupted("recovery_without_progress")
        if reason == "UNSPECIFIED" and not system_error and attempt < RECOVERY_LIMIT:
            if not session_id:
                interrupted("missing_conversation")
            emit(
                {
                    "type": "session.recovery_requested",
                    "reason": "sdk_turn_without_completed_response",
                    "attempt": attempt + 1,
                    "limit": RECOVERY_LIMIT,
                    "conversation_id": session_id,
                    "prompt": RECOVERY_PROMPT,
                }
            )
            prompt = RECOVERY_PROMPT
            previous_index = max(previous_index, last_model_index)
            recovery_state.used += 1
            continue
        emit(
            {
                "type": "session.interrupted",
                "reason": "sdk_turn_without_completed_response"
                if reason == "UNSPECIFIED"
                else "sdk_stop_reason",
                "sdk_stop_reason": reason,
                "conversation_id": session_id,
            }
        )
        raise AgentRuntimeInterrupted(f"Antigravity turn interrupted: {reason}")


async def run_agent(factory, prompt, emit, stop_report=None, *, session_id=None, observe=None):
    """Reconnect only failed SDK transports, restoring the same native session.

    Prompt recovery and connection recovery share the same two-attempt limit.
    Closing the old context precedes opening a replacement; no parallel native
    loop, changed model, repeated tool or fresh conversation is introduced.
    """
    recovery = RecoveryState(session_id)
    while True:
        resumed = recovery.session_id
        try:
            async with bounded_agent(factory(resumed), emit, observe=observe) as agent:
                logged = False

                def record(event):
                    nonlocal logged
                    identity = agent.conversation_id
                    if identity and not logged:
                        emit(
                            {
                                "type": "session.started",
                                "conversation_id": identity,
                                "resumed": bool(resumed),
                            }
                        )
                        logged = True
                    emit(event)

                if resumed:
                    record(
                        {
                            "type": "session.restored",
                            "conversation_id": agent.conversation_id,
                            "requested_session_id": resumed,
                            "restored_steps": len(agent.conversation.history),
                            "process_memory_restored": False,
                        }
                    )
                await run_session(
                    agent,
                    prompt,
                    record,
                    stop_report,
                    observe=observe,
                    expected_session_id=resumed,
                    recovery_state=recovery,
                )
            return
        except AgentRuntimeInterrupted as exc:
            if not exc.recoverable or not recovery.session_id or recovery.used >= RECOVERY_LIMIT:
                raise
            if observe:
                try:
                    status = await observe()
                except Exception as error:
                    raise AgentRuntimeInterrupted(
                        "Controller clock unavailable before SDK reconnect"
                    ) from error
                if status.get("stop_reason"):
                    raise
            recovery.used += 1
            emit(
                {
                    "type": "session.recovery_requested",
                    "reason": exc.code,
                    "mode": "connection",
                    "attempt": recovery.used,
                    "limit": RECOVERY_LIMIT,
                    "conversation_id": recovery.session_id,
                    "prompt": RECOVERY_PROMPT,
                }
            )
            prompt = RECOVERY_PROMPT
