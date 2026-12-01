"""Read the pinned Codex CLI's per-response accounting from a host-owned rollout."""

import json

FIELDS = {
    "input_tokens": "input_tokens",
    "cached_input_tokens": "cached_input_tokens",
    "output_tokens": "output_tokens",
    "reasoning_output_tokens": "reasoning_tokens",
}


def rollout_rows(stream):
    """Ignore unrelated payloads. A live writer may still be appending the last line."""
    while True:
        start = stream.tell()
        line = stream.readline()
        if not line.endswith(b"\n"):
            stream.seek(start)
            return
        # Some unrelated items contain large tool results. Parse only accounting rows.
        prefix = line[:512]
        if b'"token_usage_record"' not in prefix and b'"compacted"' not in prefix:
            yield None
            continue
        row = json.loads(line)
        if row["type"] == "compacted":
            yield {"compacted": True}
        elif row["type"] == "token_usage_record":
            p = row["payload"]
            raw = p["usage"]
            usage = {target: raw[source] for source, target in FIELDS.items()}
            if (
                not isinstance(p["response_id"], str)
                or not p["response_id"]
                or any(type(v) is not int or v < 0 for v in usage.values())
                or usage["cached_input_tokens"] > usage["input_tokens"]
                or usage["reasoning_tokens"] > usage["output_tokens"]
                or raw["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]
            ):
                raise ValueError("Invalid Codex response accounting")
            yield {
                "id": p["response_id"],
                "turn": p["turn_id"],
                "timestamp": row["timestamp"],
                "usage": usage,
            }
        else:
            yield None
