"""Observable timing markers, without command text or reasoning content."""

import math


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def agent_marks(event, activity):
    """A completion may only close a matching start; tool results often omit the name."""
    kind = activity.get("kind")
    if event.get("type") == "gtoc.command" and event.get("phase") in ("started", "completed"):
        yield ("command", event.get("id"), event["phase"])
    if event.get("tool_name") == "terminal" and isinstance(event.get("kind"), str):
        # The official OpenHands SDK pairs terminal calls and observations by tool_call_id.
        phase = {
            "ActionEvent": "started",
            "ObservationEvent": "completed",
            "AgentErrorEvent": "failed",
            "UserRejectObservation": "cancelled",
        }.get(event.get("kind"))
        if phase:
            yield ("command", event.get("tool_call_id"), phase)
    if kind in {"command_execution", "mcp_tool_call"}:
        phase = activity.get("phase")
        item = event.get("item")
        if (
            kind == "command_execution"
            or phase != "started"
            or (isinstance(item, dict) and item.get("tool") in ("run_command", "exec", "Bash"))
        ):
            yield ("command", activity.get("id"), phase)
    for tool in activity.get("tools", []):
        if tool.get("phase") != "started" or tool.get("name") in ("mcp__gtoc__exec", "Bash"):
            yield ("command", tool.get("id"), tool.get("phase"))
    if event.get("type") == "assistant":
        milliseconds = event.get("thinking_duration_ms")
        if finite(milliseconds) and milliseconds >= 0:
            yield ("thinking", event.get("uuid"), milliseconds / 1000)
    if kind == "sdk.step" and event.get("step_type") == "THINKING":
        phase = {"ACTIVE": "started", "DONE": "completed"}.get(event.get("status"))
        if phase:
            yield ("thinking", event.get("id"), phase)


def provider_mark(event):
    """Only explicit stream block boundaries carry a reasoning duration."""
    kind = event.get("type", "")
    if not isinstance(kind, str):
        return None
    if kind in {"response.output_item.added", "response.output_item.done"}:
        item = event.get("item") or {}
        if isinstance(item, dict) and item.get("type") == "reasoning":
            return item.get("id"), kind.endswith(".added")
    block = event.get("content_block")
    if (
        kind == "content_block_start"
        and isinstance(block, dict)
        and block.get("type") == "thinking"
    ):
        return event.get("index"), True
    if kind == "content_block_stop":
        return event.get("index"), False
    return None
