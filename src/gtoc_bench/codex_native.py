"""Official authenticated Codex app-server with a container-only execution environment.

No Codex credential is read, imported, or forwarded by the benchmark. The official
client owns login/refresh; its only executor is UID 1000 in the evaluation container.
"""

import hashlib
import json
import subprocess
import threading
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .agents import cache_environment
from .audit import AgentTrace
from .codex_host import DEFAULT_DIR, binary_path, profile_environment, verify_binary
from .codex_records import rollout_rows
from .codex_rpc import CodexRPC
from .continuation import open_regular
from .observation import regular_files
from .storage import atomic_write, utc_now

FIELDS = {
    "inputTokens": "input_tokens",
    "cachedInputTokens": "cached_input_tokens",
    "outputTokens": "output_tokens",
    "reasoningOutputTokens": "reasoning_tokens",
}


class CodexUsage:
    def __init__(self, config, store, budget):
        self.config, self.store, self.budget = config, store, budget
        self.previous = dict.fromkeys(FIELDS, 0)
        self.totals = dict.fromkeys(FIELDS.values(), 0)
        self.active = False
        self.finished = False
        self.observations = 0
        self.regression = False
        self.uncertain_recorded = False

    def unknown(self):
        if self.active and not self.uncertain_recorded:
            self.budget.add_usage({"quality": "unknown"})
            self.uncertain_recorded = True

    @property
    def pending_responses(self):
        return int(self.active and not self.finished)

    def status(self):
        return {
            "schema_version": 1,
            "source": "official_codex_cli",
            "totals": self.totals.copy(),
            "observations": self.observations,
            "pending_responses": self.pending_responses,
            "counter_regression": self.regression,
            "timeline_quality": "partial"
            if self.regression or self.uncertain_recorded
            else "reported",
        }

    def observe(self, params):
        total = params["tokenUsage"]["total"]
        if any(type(total.get(k)) is not int or total[k] < 0 for k in FIELDS):
            raise ValueError("Invalid native Codex token counters")
        with self.store.lock:
            if not self.active:
                self.previous = {k: total[k] for k in FIELDS}
                return
            delta = {k: total[k] - self.previous[k] for k in FIELDS}
            if any(v < 0 for v in delta.values()):
                self.regression = True
                self.store.event(
                    "native_usage_counter_regression",
                    source="official_codex_cli",
                    previous=self.previous,
                    reported=total,
                )
                self.budget.stop("infrastructure_failure")
                return
            if not any(delta.values()):
                return
            self.previous = {k: total[k] for k in FIELDS}
            self.record({FIELDS[k]: v for k, v in delta.items()}, params.get("turnId"))

    def record(self, usage, turn, response_id=None):
        with self.store.lock:
            usage = dict(usage, quality="reported", source="official_codex_cli")
            self.budget.add_usage(usage)
            self.observations += 1
            identifier = f"native-codex-{self.observations:06d}"
            for k in self.totals:
                self.totals[k] += usage[k]
            self.store.write(
                f"requests/{identifier}/metadata.json",
                {
                    "source": "official_codex_cli",
                    "observation": "response_record"
                    if response_id
                    else "cumulative_token_counter_delta",
                    "upstream_request_count_known": response_id is not None,
                    "model": self.config["model"]["id"],
                    "turn_id": turn,
                    "response_id": response_id,
                    "usage": usage,
                },
            )
            self.store.event(
                "model_request_finished",
                request_id=identifier,
                usage=usage,
                model=self.config["model"]["id"],
                source="official_codex_cli",
            )


def environment_config(container):
    if not container.startswith("gtoc-") or any(
        c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in container
    ):
        raise ValueError("Invalid benchmark container name")
    # include_local=false is a security boundary, not a prompt instruction.
    args = [
        "exec",
        "-i",
        "--user",
        "1000:1000",
        "--workdir",
        "/workspace",
    ]
    env = {
        "HOME": "/workspace",
        "CODEX_HOME": "/workspace/.codex-executor",
        "GTOC_ENDPOINT": "http://127.0.0.1:8765",
        "PYTHONPATH": "/opt/gtoc/src",
        "GTOC_BENCH_ROOT": "/opt/gtoc",
        "PYTHONUSERBASE": "/workspace/.local",
        "PATH": "/workspace/.local/bin:/opt/conda/bin:/opt/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "PIP_INDEX_URL": "http://127.0.0.1:8765/packages/simple/",
        "PIP_TRUSTED_HOST": "127.0.0.1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PKG_CONFIG_PATH": "/opt/conda/lib/pkgconfig",
        "NO_PROXY": "127.0.0.1,localhost",
        "LANG": "C.UTF-8",
        **cache_environment(),
    }
    for key, value in env.items():
        args += ["--env", f"{key}={value}"]
    args += [container, "codex", "exec-server", "--listen", "stdio"]
    return (
        'default = "gtoc"\ninclude_local = false\n[[environments]]\nid = "gtoc"\nprogram = "docker"\nargs = '
        + json.dumps(args)
        + "\ninitialize_timeout_sec = 60\n"
    )


def last_usage(path):
    previous = dict.fromkeys(FIELDS, 0)
    with path.open() as stream:
        for line in stream:
            event = json.loads(line)
            payload = event.get("payload") or {}
            if event.get("type") == "event_msg" and payload.get("type") == "token_count":
                total = (payload.get("info") or {}).get("total_token_usage")
                if isinstance(total, dict):
                    previous = {
                        k: total.get(
                            {
                                "inputTokens": "input_tokens",
                                "cachedInputTokens": "cached_input_tokens",
                                "outputTokens": "output_tokens",
                                "reasoningOutputTokens": "reasoning_output_tokens",
                            }[k],
                            0,
                        )
                        for k in FIELDS
                    }
    return previous


class NativeCodex:
    def __init__(self, config, store, budget, container, trace=None):
        self.config, self.store, self.budget, self.container = config, store, budget, container
        self.base, self.env = profile_environment(
            config["provider"].get("auth_dir", DEFAULT_DIR), config["provider"]["profile"]
        )
        self.home = Path(self.env["CODEX_HOME"])
        self.lease = self.base.lock(timeout=0)
        self.lease.__enter__()
        self.usage = CodexUsage(config, store, budget)
        self.trace = trace or AgentTrace(store, budget, "codex")
        self.rpc = self.process = self.thread = None
        self.thread_id = self.turn_id = self.rollout = None
        self.record_lock = threading.Lock()
        self.record_offset = 0
        self.seen_responses = set()
        self.last_rpc_usage = None
        self.running = False
        self.closing = False
        self.error = None

    def settings(self):
        model = self.config["model"]
        return "\n".join(
            [
                'model_provider = "openai"',
                'forced_login_method = "chatgpt"',
                'cli_auth_credentials_store = "file"',
                'approval_policy = "never"',
                'sandbox_mode = "danger-full-access"',
                "model = " + json.dumps(model["id"]),
                "model_reasoning_effort = " + json.dumps(model["reasoning"]),
                'web_search = "disabled"',
                "check_for_update_on_startup = false",
                "[features]",
                *[
                    key + " = false"
                    for key in [
                        "apps",
                        "plugins",
                        "hooks",
                        "memories",
                        "browser_use",
                        "computer_use",
                        "image_generation",
                        "skill_search",
                        "tool_suggest",
                        "multi_agent",
                        "multi_agent_v2",
                        "daemon_auto_start",
                        "shell_snapshot",
                        "fast_mode",
                        "ultrafast_mode",
                        "unbounded_connection_retries",
                    ]
                ],
                "[analytics]",
                "enabled = false",
                "[feedback]",
                "enabled = false",
                "",
            ]
        )

    def connect(self, notify=None):
        rpc = CodexRPC(
            [str(binary_path()), "app-server", "--strict-config", "--listen", "stdio://"],
            self.env,
            self.home,
            notify=notify,
            stderr=lambda data: self.trace.feed("stderr", data) if self.running else None,
        )
        try:
            rpc.initialize()
        except Exception:
            rpc.close()
            raise
        return rpc

    def preflight(self):
        binary = verify_binary()
        atomic_write(self.home / "config.toml", self.settings().encode())
        atomic_write(self.home / "environments.toml", b"include_local = false\n")
        rpc = self.connect()
        try:
            account = rpc.call("account/read", {"refreshToken": True}).get("account")
            if not account or account.get("type") != "chatgpt":
                raise ValueError("Native ChatGPT login required: gtoc auth login codex")
            models, cursor = [], None
            while True:
                result = rpc.call(
                    "model/list", {"limit": 100, "includeHidden": True, "cursor": cursor}
                )
                models.extend(result["data"])
                cursor = result.get("nextCursor")
                if not cursor:
                    break
            selected = next(
                (m for m in models if m.get("model", m.get("id")) == self.config["model"]["id"]),
                None,
            )
            if not selected or self.config["model"]["reasoning"] not in [
                x["reasoningEffort"] for x in selected.get("supportedReasoningEfforts", [])
            ]:
                raise ValueError(
                    "Pinned Codex does not advertise the exact model/reasoning; fallback is prohibited"
                )
            self.store.write("provider-model.json", selected)
            self.store.write("native-quota-before.json", rpc.call("account/rateLimits/read", {}))
            return {
                "auth_method": "codex_subscription",
                "billing_mode": "subscription",
                "profile": self.config["provider"]["profile"],
                "account_ref": hashlib.sha256(
                    json.dumps(account, sort_keys=True).encode()
                ).hexdigest(),
                "actual_cost": None,
                "native_binary": binary,
                "execution_mode": "official_codex_remote_executor",
                "local_executor_enabled": False,
                "usage_source": "official_codex_cli",
            }
        finally:
            rpc.close()

    def restored_session(self, run_path):
        continuation = (
            json.loads((run_path / "continuation.json").read_text())
            if (run_path / "continuation.json").exists()
            else {}
        )
        if not continuation.get("session_id"):
            return None
        relative = (
            continuation.get("session_artifact") or "workspace/" + continuation["session_file"]
        )
        with open_regular(run_path, relative) as source:
            data = source.read()
        if hashlib.sha256(data).hexdigest() != continuation["session_sha256"]:
            raise ValueError("Recovered Codex session changed")
        # Paginated context loading resolves the thread again by its filename,
        # even after an explicit path resume. Keep a discoverable canonical name.
        session_id = str(uuid.UUID(continuation["session_id"]))
        head = json.loads(data.split(b"\n", 1)[0])
        timestamp = (
            datetime.fromisoformat(head["payload"]["timestamp"].replace("Z", "+00:00"))
            .astimezone(UTC)
            .strftime("%Y-%m-%dT%H-%M-%S")
        )
        directory = self.home / "sessions" / "imports" / session_id
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / f"rollout-{timestamp}-{session_id}.jsonl"
        # A paginated thread has one authoritative rollout path. Duplicate
        # imports can poison a rebuilt index even when sqlite_home is fresh.
        for relative, stream, _ in regular_files(self.home / "sessions", limit=200000):
            path = self.home / "sessions" / relative
            if path == target or session_id not in path.name:
                continue
            if json.loads(stream.readline()).get("payload", {}).get("id") != session_id:
                raise ValueError("Conflicting native Codex session identity")
            archived = self.home / "import-archive" / run_path.name / relative
            archived.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if archived.exists():
                raise ValueError("Native import archive already exists")
            path.rename(archived)
        atomic_write(target, data)
        self.usage.previous = last_usage(target)
        return target

    def executor_preflight(self):
        """Test the real unprivileged CLI route before spending any model budget."""
        entry = tomllib.loads(environment_config(self.container))["environments"][0]
        command = [entry["program"], *entry["args"][:-4], "/usr/local/bin/gtoc", "status", "--json"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        if result.returncode:
            self.store.write(
                "native-executor-preflight.json",
                {
                    "status": "failed",
                    "model_turns": 0,
                    "uid": 1000,
                    "returncode": result.returncode,
                    "stderr": result.stderr[-4000:],
                },
            )
            raise ValueError(
                "Agent cannot call the benchmark CLI; see native-executor-preflight.json"
            )
        status = json.loads(result.stdout)
        if status.get("run_id") != self.store.path.name:
            raise ValueError("Native executor reached a different benchmark run")
        self.store.write(
            "native-executor-preflight.json",
            {
                "status": "passed",
                "model_turns": 0,
                "uid": 1000,
                "benchmark_cli_roundtrip": True,
                "run_id": status["run_id"],
                "cpu_limit": status["cpu_limit"],
            },
        )

    def start(self, prompt, run_path):
        # A fresh index avoids stale paths from a previous segment of this session.
        atomic_write(
            self.home / "config.toml",
            (
                "sqlite_home = "
                + json.dumps(str(self.home / "indexes" / run_path.name))
                + "\n"
                + self.settings()
            ).encode(),
        )
        atomic_write(self.home / "environments.toml", environment_config(self.container).encode())
        restored = self.restored_session(run_path)
        self.rpc = self.connect(self.notify)
        self.process, self.thread = self.rpc.process, self.rpc.thread
        options = {
            "model": self.config["model"]["id"],
            "modelProvider": "openai",
            "cwd": "/workspace",
            "approvalPolicy": "never",
            "sandbox": "danger-full-access",
            "serviceTier": None,
        }
        if restored:
            continuation = json.loads((run_path / "continuation.json").read_text())
            options.update(
                threadId=continuation["session_id"], path=str(restored), excludeTurns=True
            )
            result = self.rpc.call("thread/resume", options)
        else:
            result = self.rpc.call(
                "thread/start",
                options
                | {
                    "experimentalRawEvents": True,
                    "environments": [{"environmentId": "gtoc", "cwd": "/workspace"}],
                },
            )
        if (
            result["model"] != self.config["model"]["id"]
            or result.get("reasoningEffort") != self.config["model"]["reasoning"]
            or result.get("serviceTier") not in {None, "default", "standard"}
        ):
            raise ValueError("Native Codex changed model, effort or service tier")
        environments = result["thread"].get("environments")
        if not environments or any(e["environmentId"] != "gtoc" for e in environments):
            raise ValueError("Codex has no exclusive container environment; refusing inference")
        self.thread_id = result["thread"]["id"]
        self.rollout = Path(result["thread"]["path"])
        if not self.rollout.is_relative_to(self.home):
            raise ValueError("Codex session is outside its private profile")
        self.store.event(
            "native_execution_verified",
            environment="gtoc",
            include_local=False,
            model=result["model"],
            reasoning=result.get("reasoningEffort"),
            service_tier=result.get("serviceTier"),
            session_restored=bool(restored),
        )
        self.trace.feed(
            "stdout",
            (json.dumps({"type": "thread.started", "thread_id": self.thread_id}) + "\n").encode(),
        )
        self.running = self.usage.active = True
        result = self.rpc.call(
            "turn/start",
            {
                "threadId": self.thread_id,
                "input": [{"type": "text", "text": prompt, "text_elements": []}],
                "model": self.config["model"]["id"],
                "effort": self.config["model"]["reasoning"],
                "serviceTier": None,
                "environments": [{"environmentId": "gtoc", "cwd": "/workspace"}],
            },
        )
        self.turn_id = result["turn"]["id"]

    def notify(self, message):
        method, params = message.get("method", ""), message.get("params") or {}
        if method == "thread/tokenUsage/updated":
            if self.usage.active:
                self.last_rpc_usage = params
            else:
                self.usage.observe(params)
        elif method in {"item/started", "item/completed"}:
            item = dict(params["item"])
            item["type"] = {
                "commandExecution": "command_execution",
                "fileChange": "file_change",
                "agentMessage": "agent_message",
                "mcpToolCall": "mcp_tool_call",
            }.get(item.get("type"), item.get("type"))
            if "aggregatedOutput" in item:
                item["aggregated_output"] = item["aggregatedOutput"]
            if "exitCode" in item:
                item["exit_code"] = item["exitCode"]
            self.trace.feed(
                "stdout",
                (json.dumps({"type": method.replace("/", "."), "item": item}) + "\n").encode(),
            )
        elif method == "error":
            self.error = params.get("error", params)
            self.store.event(
                "native_provider_error",
                source="official_codex_cli",
                details=self.error,
                will_retry=params.get("willRetry"),
            )
            info = self.error.get("codexErrorInfo") if isinstance(self.error, dict) else None
            if isinstance(info, str) and info in {"usageLimitExceeded", "rateLimitExceeded"}:
                self.usage.unknown()
                self.budget.stop("provider_unavailable")
        elif method == "turn/completed":
            self.usage.finished = True
            self.store.event(
                "native_turn_completed", source="official_codex_cli", turn=params["turn"]
            )
            status = params["turn"]["status"]
            if status != "completed":
                self.usage.unknown()
            error = params["turn"].get("error") or self.error or {}
            reason = (
                "agent_finished"
                if status == "completed"
                else "provider_unavailable"
                if any(
                    x in json.dumps(error).lower()
                    for x in ("usagelimit", "ratelimit", "usage_limit", "rate_limit", "quota")
                )
                else "agent_error"
            )
            self.budget.stop(reason)
        elif (
            method in {"gtoc/rpcError", "gtoc/processExited"} and self.running and not self.closing
        ):
            self.store.event("native_client_error", source="official_codex_cli", details=params)
            self.budget.stop("infrastructure_failure")
        elif method == "model/rerouted":
            self.store.event("native_model_changed", details=params)
            self.budget.stop("configuration_error")

    def read_usage_records(self):
        if not self.turn_id or not self.rollout:
            return
        with self.record_lock:
            try:
                stream = open_regular(self.home, str(self.rollout.relative_to(self.home)))
            except FileNotFoundError:
                return
            with stream:
                stream.seek(self.record_offset)
                for row in rollout_rows(stream):
                    if (
                        row
                        and row.get("turn") == self.turn_id
                        and row["id"] not in self.seen_responses
                    ):
                        self.usage.record(row["usage"], self.turn_id, row["id"])
                        self.seen_responses.add(row["id"])
                    self.record_offset = stream.tell()

    def heartbeat(self):
        if self.rpc:
            self.rpc.heartbeat()
            try:
                self.read_usage_records()
            except (KeyError, TypeError, ValueError) as exc:
                self.store.event("native_usage_record_invalid", error_type=type(exc).__name__)
                self.usage.unknown()
                raise RuntimeError("Invalid native usage record") from exc

    def close(self):
        self.closing = True
        try:
            if self.rpc:
                if self.running and not self.usage.finished:
                    self.store.event(
                        "native_cancel_requested",
                        source="official_codex_cli",
                        reason=self.budget.reason,
                        requested_utc=utc_now(),
                        upstream_cancellation_confirmed=False,
                    )
                    if self.thread_id and self.turn_id:
                        try:
                            self.rpc.call(
                                "turn/interrupt",
                                {"threadId": self.thread_id, "turnId": self.turn_id},
                                timeout=3,
                            )
                        except (OSError, ValueError, RuntimeError, TimeoutError):
                            pass
                    self.usage.unknown()
                self.rpc.close()
                self.read_usage_records()
                if self.last_rpc_usage:
                    total = self.last_rpc_usage["tokenUsage"]["total"]
                    if not self.seen_responses:
                        self.store.event("native_usage_fallback", reason="no_per_response_records")
                        self.usage.observe(self.last_rpc_usage)
                    elif any(
                        total[k] - self.usage.previous[k] > self.usage.totals[field]
                        for k, field in FIELDS.items()
                    ):
                        self.store.event(
                            "native_usage_incomplete",
                            reason="response_records_below_rpc",
                            rpc_total=total,
                            baseline=self.usage.previous,
                            response_totals=self.usage.totals,
                        )
                        self.usage.unknown()
                # Once the transport has exited, no request remains live locally.
                # Interrupted in-flight usage was already retained as unknown.
                self.usage.active = False
                self.store.event(
                    "native_client_stopped",
                    source="official_codex_cli",
                    reason=self.budget.reason,
                    stopped_utc=utc_now(),
                    upstream_cancellation_confirmed=False,
                )
            if self.rollout:
                relative = str(self.rollout.relative_to(self.home))
                with open_regular(self.home, relative) as source:
                    data = source.read()
                atomic_write(self.store.path / "native-client/session.jsonl", data)
                self.store.write(
                    "native-session.json",
                    {
                        "session_id": self.thread_id,
                        "session_file": "native-client/session.jsonl",
                        "session_sha256": hashlib.sha256(data).hexdigest(),
                        "session_location": "host",
                        "credentials_included": False,
                    },
                )
            self.store.write("native-usage.json", self.usage.status())
        finally:
            self.lease.__exit__(None, None, None)
