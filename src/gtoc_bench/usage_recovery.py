"""Read-only reconstruction of native token telemetry for the comparative report."""

import bisect
import json
from datetime import datetime

from .codex_records import rollout_rows


def recover_compactions(path, observations):
    """Accept a correction only when every ordinary response matches the sealed ledger."""
    if not path or not observations:
        return []
    turns = {o[3] for o in observations if o[3]}
    expected = [o[0] for o in observations]
    ordinary, compact, seen = [], [], set()
    previous = None
    with path.open("rb") as stream:
        for row in rollout_rows(stream):
            if row and row.get("compacted"):
                if previous:
                    compact.append(previous)
                previous = None
                continue
            if previous:
                ordinary.append(previous["usage"])
            previous = None
            if row and (not turns or row["turn"] in turns) and row["id"] not in seen:
                previous = row
                seen.add(row["id"])
        if previous:
            ordinary.append(previous["usage"])
    if ordinary != expected or not compact:
        return []
    # The UTC and active-clock timestamps on surrounding observations account for
    # pauses. Clamp to those observed boundaries when delivery was delayed.
    utc = [datetime.fromisoformat(o[1]).timestamp() for o in observations]
    if utc != sorted(utc):
        return []
    elapsed = [o[2] for o in observations]
    recovered = []
    for row in compact:
        timestamp = datetime.fromisoformat(row["timestamp"]).timestamp()
        idx = bisect.bisect_right(utc, timestamp)
        anchor = max(0, idx - 1)
        t = max(0, elapsed[anchor] + timestamp - utc[anchor])
        if idx < len(utc):
            t = min(t, elapsed[idx])
        recovered.append((t, row["id"], row["usage"]))
    return sorted(recovered)


class ClaudeReasoning:
    def __init__(self):
        self.messages = {}
        self.session = None

    def observe(self, request_id, usage, cumulative):
        raw = usage.get("raw") or {}
        thinking = (raw.get("output_tokens_details") or {}).get("thinking_tokens")
        output = raw.get("output_tokens")
        if type(thinking) is not int or type(output) is not int or not 0 <= thinking <= output:
            return
        if cumulative:
            self.session = output, thinking
        else:
            old = self.messages.get(request_id, (0, 0))
            if output >= old[0] and thinking >= old[1]:
                self.messages[request_id] = (output, thinking)

    def resolve(self, input_tokens, output, model, stdout):
        covered = sum(x[0] for x in self.messages.values())
        thinking = sum(x[1] for x in self.messages.values())
        if self.session and self.session[0] == output:
            return self.session[1], 0
        if covered == output:
            return thinking, 0
        if stdout:
            # Look only at official result records. Some trace policies truncate
            # individual stdout lines, in which case only matched evidence counts.
            with stdout.open("rb") as stream:
                for line in stream:
                    if b'"modelUsage"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("type") != "result" or set(event.get("modelUsage") or {}) != {
                        model
                    }:
                        continue
                    u = event["modelUsage"][model]
                    total_in = sum(
                        u.get(k, 0)
                        for k in ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens")
                    )
                    final = u.get("thinkingTokens")
                    if (
                        total_in == input_tokens
                        and u.get("outputTokens") == output
                        and type(final) is int
                        and 0 <= final <= output
                    ):
                        return final, 0
        if covered > output:
            return 0, output
        return thinking, output - covered
