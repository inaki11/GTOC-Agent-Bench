"""Reconstruct measured activity on the controller's active clock."""

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from .activity_timing import agent_marks, finite
from .artifact_io import read_bytes
from .gateway import UsageTracker

KINDS = ("thinking", "model", "command", "validator")
BUCKETS = (
    "thinking",
    "model_other",
    "command",
    "validator",
    "thinking_overlap",
    "model_overlap",
    "unobserved",
)
SERIES = ("thinking", "command", "validator", "thinking_per_validation", "submission_interval")
DECILES = 10


def budget_decile(seconds, budget):
    return max(0, min(DECILES - 1, int(seconds / budget * DECILES)))


class SegmentActivity:
    def __init__(self, root=None, copies=()):
        self.root = root
        self.copies = [Path(p) for p in copies]
        self.seals = {}
        self.artifact_copies = set()
        self.spans = []
        self.provider_spans = []
        self.starts = {}
        self.closed = set()
        self.receipts = {}
        self.judges = {}
        self.sources = set()
        self.canonical_marks = False

    def artifact(self, *paths):
        """Use one copy per artifact, checking supplementary files against their seal."""
        for root in (self.root, *self.copies):
            for original in paths:
                path = original if root == self.root else root / original.relative_to(self.root)
                if not path.is_file():
                    continue
                if any(p.is_symlink() for p in (path, *path.parents)):
                    raise ValueError(f"Timing artifacts cannot follow symlinks: {path}")
                if root == self.root:
                    return path
                name = original.relative_to(self.root).as_posix()
                for base in (self.root, root):
                    if base not in self.seals:
                        seal = base / "integrity.json"
                        self.seals[base] = (
                            json.loads(read_bytes(seal, limit=128 * 1024**2))["files"]
                            if seal.is_file()
                            else {}
                        )
                    expected = self.seals[base].get(name)
                    if expected:
                        break
                if not expected:
                    continue
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError(f"Timing artifact disagrees with its seal: {path}")
                self.artifact_copies.add(str(root))
                return path
        return None

    def mark(self, kind, key, phase, t):
        if not isinstance(key, (int, str)) or not finite(t):
            return
        identity = (kind, key)
        if identity in self.closed:
            return
        if phase == "started":
            self.starts.setdefault(identity, t)
            return
        if finite(phase) and phase >= 0:
            start = t - phase
        elif phase in ("completed", "failed", "cancelled") and identity in self.starts:
            start = self.starts.pop(identity)
        else:
            return
        if start <= t:
            self.closed.add(identity)
            self.spans.append((kind, start, t))

    def event(self, e):
        kind, t = e["type"], e["elapsed_seconds"]
        sid, rid = e.get("submission_id"), e.get("request_id")
        if e.get("preflight"):
            return
        if kind in {"submission_accepted", "validation_requested"}:
            self.receipts.setdefault(sid, t)
        elif kind == "submission_rejected" and e.get("reason") == "cutoff_during_persistence":
            self.receipts.pop(sid, None)
        elif kind == "validation_phase":
            self.judges.setdefault(sid, {}).setdefault(e.get("phase"), t)
        elif kind in {"submission_evaluated", "validation_late_verdict"} and e.get("verdict"):
            # The durable receipt is also the score curve's clock, including at decile boundaries.
            self.receipts[sid] = e["verdict"]["received_elapsed_seconds"]
            self.judges.setdefault(sid, {}).setdefault("verdict", t)
        elif kind == "model_request_started":
            self.mark("model", rid, "started", t)
        elif kind == "model_transport_closed":
            self.mark("model", rid, "completed", t)
        elif kind == "model_request_finished":
            usage = e.get("usage") or {}
            if usage.get("observation") == "message_start":
                self.mark("model", rid, "started", t)
            elif (
                usage.get("observation") == "message_stop"
                or usage.get("source") != "official_claude_cli"
            ):
                self.mark("model", rid, "completed", t)
        elif kind == "agent_activity" and "timing_marks" in e:
            self.canonical_marks = True
            for mark in e["timing_marks"]:
                self.mark(*mark, t)

    def provider(self, directory, metadata):
        if "reasoning_intervals" in metadata:
            spans = metadata["reasoning_intervals"]
        else:
            # Older gateways archived timestamped chunks, sometimes split mid-frame.
            path = self.artifact(directory / "response.jsonl", directory / "response.jsonl.gz")
            if path is None:
                return
            raw = read_bytes(path, limit=128 * 1024**2, compressed=path.suffix == ".gz")
            tracker = UsageTracker("responses", lambda: timestamp)
            for line in raw.splitlines(keepends=True):
                if not line.endswith(b"\n"):
                    break
                row = json.loads(line)
                timestamp = row["elapsed_seconds"]
                tracker.feed(row["data"].encode())
            spans = tracker.reasoning_intervals
        for start, end in spans:
            if finite(start) and finite(end) and end >= start:
                self.provider_spans.append(("thinking", start, end))

    def finish(self, path, *, mcp_clock_aligned=False):
        trace = None if self.canonical_marks else self.artifact(path / "agent/transcript.jsonl")
        if trace is not None:
            with trace.open("rb") as stream:
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    row = json.loads(line)
                    for mark in agent_marks(
                        row.get("native_event") or {}, row.get("activity") or {}
                    ):
                        self.mark(*mark, row["elapsed_seconds"])
        if any(k == "thinking" for k, _ in self.closed):
            self.sources.add("agent_reported_thinking")
        elif self.provider_spans:
            self.sources.add("provider_reasoning_stream")
            self.spans.extend(self.provider_spans)
        tools = self.artifact(path / "native-client/tools.jsonl") if mcp_clock_aligned else None
        if tools is not None:
            # The host MCP uses monotonic wall time since budget.start. Its execution
            # boundaries are more precise than delivery of transcript tool blocks.
            host = SegmentActivity()
            for row in read_bytes(tools, limit=128 * 1024**2).splitlines(keepends=True):
                if not row.endswith(b"\n"):
                    break
                entry = json.loads(row)
                if entry.get("source") != "trusted_mcp_server":
                    continue
                phase = {
                    "tool_started": "started",
                    "tool_finished": "completed",
                    "tool_error": "failed",
                }.get(entry["type"])
                if phase and (phase != "started" or entry.get("tool") == "exec"):
                    host.mark("command", entry.get("call_id"), phase, entry["elapsed_seconds"])
            if host.spans:
                self.spans = [span for span in self.spans if span[0] != "command"] + host.spans
                self.starts = {
                    k: v for k, v in self.starts.items() if k[0] != "command"
                } | host.starts
                self.sources.add("host_mcp_exec")
        if "host_mcp_exec" not in self.sources and any(k == "command" for k, _ in self.closed):
            self.sources.add("command_call")
        if any(k == "model" for k, _ in self.closed):
            self.sources.add("model_request_or_message_stream")
        for sid, received in self.receipts.items():
            phases = self.judges.get(sid, {})
            if "started" in phases and "finished" in phases:
                self.spans.append(("validator", phases["started"], phases["finished"]))
                self.sources.add("validator_phases")
            elif "verdict" in phases:
                self.spans.append(("validator", received, phases["verdict"]))
                self.sources.add("receipt_to_verdict")
        return self


def validation_counts(attempts, verdicts, improvements):
    valid = verdicts.get("valid", 0)
    return {
        "attempts": attempts,
        "valid": valid,
        "without_verdict": attempts - sum(verdicts.values()),
        "valid_fraction": valid / attempts if attempts else None,
        "improvements": improvements,
        "improvement_fraction": improvements / attempts if attempts else None,
    }


def summarize_activity(segments, budget, improvements=()):
    """Partition by union. A nested evaluation belongs to the validator, not twice to execution."""
    samples = [{key: [] for key in SERIES} for _ in range(DECILES)]
    admissions = [0] * DECILES
    gains = [0] * DECILES
    for point in improvements:
        gains[budget_decile(point["seconds"], budget)] += 1
    changes = defaultdict(Counter)
    sources = set()
    receipts = []
    offset = 0.0
    counts = Counter()

    def sample(kind, when, seconds):
        slot = budget_decile(when, budget)
        samples[slot][kind].append(seconds)

    for activity, duration in segments:
        limit = max(0, min(duration, budget - offset))
        sources.update(activity.sources)
        for kind, a, b in activity.spans:
            if not (finite(a) and finite(b)) or b < 0 or a > limit or b < a:
                continue
            start, end = max(0, a), min(limit, b)
            changes[offset + start][kind] += 1
            changes[offset + end][kind] -= 1
            counts[kind] += 1
            if a >= 0 and b <= limit and kind in SERIES:
                sample(kind, offset + start, b - a)
        for t in activity.receipts.values():
            admissions[budget_decile(offset + t, budget)] += 1
            if 0 <= t <= limit:
                receipts.append(t + offset)
                changes[t + offset]
        offset += limit
    changes[offset]
    execution_seen = bool(counts["command"] or counts["validator"])
    observable = {
        "thinking": bool(counts["thinking"]),
        "model_other": bool(counts["model"]),
        "command": bool(counts["command"]),
        "validator": bool(counts["validator"]),
        "thinking_overlap": bool(counts["thinking"]) and execution_seen,
        "model_overlap": bool(counts["model"]) and execution_seen,
        "unobserved": True,
    }
    active, exclusive = Counter(), dict.fromkeys(BUCKETS, 0.0)
    measured = dict.fromkeys(KINDS, 0.0)
    receipt_times = Counter(receipts)
    last = last_receipt = thinking_since = simultaneous_thinking = 0.0
    for t, change in sorted(changes.items()):
        dt = t - last
        thinking = active["thinking"] > 0
        model = thinking or active["model"] > 0
        execution = active["command"] > 0 or active["validator"] > 0
        for kind in KINDS:
            if active[kind] > 0:
                measured[kind] += dt
        if model and execution:
            bucket = "thinking_overlap" if thinking else "model_overlap"
        elif thinking:
            bucket = "thinking"
        elif model:
            bucket = "model_other"
        elif active["validator"]:
            bucket = "validator"
        elif execution:
            bucket = "command"
        else:
            bucket = "unobserved"
        exclusive[bucket] += dt
        if thinking:
            thinking_since += dt
            if execution:
                simultaneous_thinking += dt
        if t in receipt_times:
            for _ in range(receipt_times[t]):
                sample("submission_interval", t, t - last_receipt)
                last_receipt = t
            # A zero with incomplete telemetry is not evidence of zero thinking.
            if thinking_since > 0:
                sample("thinking_per_validation", t, thinking_since)
            thinking_since = 0.0
        active.update(change)
        last = t
    return {
        "seconds": offset,
        "exclusive_seconds": exclusive,
        "observable": observable,
        "measured_seconds": measured,
        "thinking_execution_overlap_seconds": simultaneous_thinking,
        "episodes": dict(counts),
        "sources": sorted(sources),
        "admissions_per_decile": admissions,
        "improvements_per_decile": gains,
        "trend": [
            {
                k: {"n": len(v), "median_seconds": median(v) if v else None}
                for k, v in bucket.items()
            }
            for bucket in samples
        ],
    }
