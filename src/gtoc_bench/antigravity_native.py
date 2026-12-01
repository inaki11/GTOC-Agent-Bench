"""Official Antigravity CLI, with solver execution delegated to the GTOC container."""

import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from .auth import Profiles
from .claude_native import NativeClaude
from .config import pins

SOURCE = "official_antigravity_cli"
FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "thinking_tokens")
MODEL = "gemini-4-neon-xhigh"


def binary_path():
    version = pins()["antigravity"]["native_cli_version"]
    return Path.home() / ".local/share/gtoc-bench/antigravity-cli" / version / "agy"


class AgyUsage:
    def __init__(self, budget, store):
        self.budget, self.store = budget, store
        self.total = dict.fromkeys(FIELDS, 0)
        self.steps = set()
        self.finished = False

    @property
    def pending_responses(self):
        return int(not self.finished and not self.budget.stopped.is_set())

    def status(self):
        return {
            "source": SOURCE, "complete": self.finished, "raw_totals": dict(self.total),
            "pending_responses": self.pending_responses,
        }

    def record(self, delta, scope, step=None):
        incoming, outgoing, cached, thinking = (delta[key] for key in FIELDS)
        report = {
            "input_tokens": incoming + cached, "output_tokens": outgoing,
            "cached_input_tokens": cached, "reasoning_tokens": thinking,
            "quality": "reported" if scope == "response" else "partial",
            "source": SOURCE, "scope": scope, "raw": delta,
        }
        request = uuid.uuid4().hex
        self.budget.add_usage(report)
        self.store.write(f"requests/{request}/usage.json", report)
        self.store.write(f"requests/{request}/metadata.json", {
            "request_id": request, "requested_model": MODEL,
            "usage_source": SOURCE, "step_index": step,
            "temporal_quality": "observed" if step is not None else "unattributed",
            "upstream_wire_available": False,
        })
        self.store.event("model_request_finished", request_id=request, usage=report)
        self.total = {key: self.total[key] + delta[key] for key in FIELDS}

    def observe(self, event):
        kind = event.get("event")
        body = event.get("step_update", {}) if kind == "step_update" else event.get("result", {})
        raw = body.get("usage")
        if not isinstance(raw, dict):
            return
        delta = {key: raw.get(key, 0) for key in FIELDS}
        if any(type(n) is not int or n < 0 for n in delta.values()):
            raise ValueError("Invalid native Antigravity token counters")
        if delta["thinking_tokens"] > delta["output_tokens"]:
            raise ValueError("Antigravity thinking exceeds output")
        if kind == "step_update" and body.get("state") == "DONE":
            key = body.get("conversation_id"), body.get("step_index")
            if key[1] is not None and key not in self.steps:
                self.steps.add(key)
                self.record(delta, "response", key[1])
        elif kind == "result":
            remainder = {key: delta[key] - self.total[key] for key in FIELDS}
            if any(n < 0 for n in remainder.values()):
                self.store.event("native_usage_counter_regression", source=SOURCE)
            elif any(remainder.values()):
                self.record(remainder, "session_reconciliation")
            self.finished = body.get("status") == "SUCCESS"

    def close(self):
        if not self.finished:
            report = {"quality": "unknown", "source": SOURCE}
            self.budget.add_usage(report)
            self.store.event("model_request_finished", request_id=uuid.uuid4().hex, usage=report)
        self.store.write("native-usage.json", self.status())


class NativeAntigravity(NativeClaude):
    """Reuse the host-client heartbeat, container preflight and shutdown guard."""

    def __init__(self, config, store, budget, container, trace):
        self.config, self.store, self.budget, self.container = config, store, budget, container
        self.trace = trace
        self.env = {
            key: os.environ[key]
            for key in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
            if key in os.environ
        }
        self.env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        base = Profiles("~/.config/gtoc-bench/antigravity-cli")
        base.prepare()
        # Official CLI processes manage their own credentials and use separate
        # conversation IDs. Host admission still bounds concurrent evaluations.
        self.session_lock = base.lock(timeout=0, shared=True)
        self.session_lock.__enter__()
        self.resumed_conversation = None
        self.process, self.thread = None, None
        self.pipe_lock = threading.Lock()
        self.usage = AgyUsage(budget, store)

    def preflight(self):
        binary = binary_path()
        expected = self.config["agent"]["version"]
        if not binary.is_file() or binary.is_symlink():
            raise ValueError("Install the pinned official Antigravity CLI before launching")
        global_config = Path.home() / ".gemini" / "config"
        mcp = global_config / "mcp_config.json"
        global_mcp = mcp.read_text().strip() if mcp.is_file() else ""
        if global_mcp and json.loads(global_mcp).get("mcpServers"):
            raise ValueError("Use a dedicated Antigravity login without global MCP servers")
        if (global_config / "hooks.json").exists():
            raise ValueError("Use a dedicated Antigravity login without global hooks")
        version = subprocess.check_output(
            [str(binary), "--version"], env=self.env, text=True, timeout=15,
        ).strip()
        if version != expected:
            raise ValueError("Antigravity CLI version mismatch")
        models = subprocess.check_output(
            [str(binary), "models"], env=self.env, text=True, timeout=30,
        )
        if not any(row.partition("\t")[0] == MODEL for row in models.splitlines()):
            raise ValueError("The official Antigravity account does not offer Neon XHigh")
        return {
            "auth_method": "antigravity_subscription", "billing_mode": "subscription",
            "actual_cost": None, "ai_credit_overages": False,
            "execution_mode": "official_cli_container_tools", "usage_source": SOURCE,
            "upstream_wire_available": False, "native_binary": {
                "version": version, "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            },
        }

    def start(self, prompt, run_path):
        directory = run_path / "native-client"
        agents = directory / ".agents"
        agents.mkdir(mode=0o700, parents=True)
        (agents / "mcp_config.json").write_text(json.dumps({
            "mcpServers": {"gtoc": {
                "command": sys.executable,
                "args": [
                    "-m", "gtoc_bench.container_tools", self.container,
                    str(directory / "tools.jsonl"), str(self.budget.started),
                ],
                "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[1])},
                "enabledTools": ["exec"],
                "timeoutSeconds": 920,
            }},
        }))
        (agents / "hooks.json").write_text(json.dumps({
            "gtoc-tool-policy": {"PreToolUse": [{
                "matcher": "*",
                "hooks": [{
                    "type": "command",
                    "command": shlex.join([
                        sys.executable, str(Path(__file__).with_name("agy_tool_policy.py")),
                        str(directory / "tool-policy.jsonl"),
                    ]),
                    "timeout": 5,
                }],
            }]},
        }))
        settings = {
            "useG1Credits": False, "modelProvider": "", "agentMode": "",
            "trustedWorkspaces": [str(directory)], "allowNonWorkspaceAccess": False,
            "permissions": {
                "deny": [f"{action}(*)" for action in (
                    "command", "unsandboxed", "read_file", "write_file", "read_url", "execute_url",
                )],
                "allow": ["mcp(gtoc/exec)"],
            },
        }
        command = [
            str(binary_path()), "--model", MODEL, "--sandbox", "--settings", json.dumps(settings),
            "--output-format", "stream-json",
        ]
        continuation_path = run_path / "continuation.json"
        if continuation_path.is_file():
            continuation = json.loads(continuation_path.read_text())
            if continuation.get("session_format") == "antigravity-cli":
                self.resumed_conversation = str(uuid.UUID(continuation["session_id"]))
                command.extend(("--conversation", self.resumed_conversation))
        command.append("--print")
        self.store.event("agent_command", command=command, source=SOURCE)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "gtoc_bench.native_guard"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        instructions = (
            "The workspace and validator are in the evaluation container. "
            "Use call_mcp_tool with ServerName gtoc, ToolName exec and Arguments containing "
            "a shell command in command and an optional timeout_seconds (1 to 900). "
            "Use it for all solver code, file accesses and validation.\n\n"
        )
        spec = {"command": command + [instructions + prompt], "env": self.env,
                "cwd": str(directory), "prompt": ""}
        self.process.stdin.write((json.dumps(spec) + "\n").encode())
        self.process.stdin.flush()
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def heartbeat(self):
        if self.process and self.process.poll() is None:
            with self.pipe_lock:
                if not self.process.stdin.closed:
                    self.process.stdin.write(b"heartbeat\n")
                    self.process.stdin.flush()

    def read(self):
        pending = b""
        try:
            for line in self.process.stdout:
                frame = json.loads(line)
                if frame["type"] == "agent_exit":
                    self.store.event("agent_exit", returncode=frame["returncode"])
                    self.budget.stop("agent_finished" if self.usage.finished else "agent_error")
                    break
                data = base64.b64decode(frame["body"])
                if frame["channel"] != "stdout":
                    self.trace.feed(frame["channel"], data)
                    continue
                pending += data
                if len(pending) > 16 * 1024**2:
                    self.budget.stop("output_limit")
                    pending = b""
                    break
                while b"\n" in pending:
                    item, pending = pending.split(b"\n", 1)
                    self.trace.feed("stdout", item + b"\n")
                    try:
                        event = json.loads(item)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    step = event.get("step_update", {})
                    if (
                        self.resumed_conversation
                        and (actual := (step or event.get("result") or {}).get("conversation_id"))
                        and actual != self.resumed_conversation
                    ):
                        self.store.event("native_conversation_mismatch", source=SOURCE)
                        self.budget.stop("agent_error")
                        return
                    if (
                        step.get("state") == "DONE"
                        and step.get("tool_name") not in {None, "call_mcp_tool", "finish"}
                    ):
                        self.store.event("native_tool_policy_violation", tool=step["tool_name"])
                        self.budget.stop("policy_violation")
                    self.usage.observe(event)
        except (ValueError, OSError):
            self.budget.stop("infrastructure_failure")
        finally:
            if pending:
                self.trace.feed("stdout", pending)
            self.usage.close()
            self.budget.stop("agent_error")
