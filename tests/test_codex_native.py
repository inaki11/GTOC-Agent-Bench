import copy
import json
import os
import sys
import tomllib
from types import SimpleNamespace

import pytest

from gtoc_bench import ROOT
from gtoc_bench.budget import Budget
from gtoc_bench.codex_host import profile_environment
from gtoc_bench.codex_native import CodexUsage, NativeCodex, environment_config
from gtoc_bench.codex_rpc import CodexRPC
from gtoc_bench.config import load_config
from gtoc_bench.storage import RunStore, read_events


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra"])
@pytest.mark.parametrize("native_auth", [True, False])
def test_container_model_catalog_is_only_used_for_in_container_inference(
    monkeypatch, model, native_auth
):
    from gtoc_bench.bridge import Bridge

    cfg = load_config(ROOT / ("configs/codex-native.yaml" if native_auth else "configs/codex.yaml"))
    cfg["model"].update(id=model, reasoning="max")
    bridge = Bridge()
    events, catalog_checks = [], []
    for method in (
        "prepare_temporary_dirs",
        "check_judge",
        "prepare_problem",
        "prepare_agent_caches",
    ):
        monkeypatch.setattr(bridge, method, lambda *args: None)
    monkeypatch.setattr(bridge, "send", lambda kind, **data: events.append((kind, data)))

    def missing_bundled_catalog(*args):
        catalog_checks.append(model)
        raise ValueError("Model absent from the unauthenticated container catalog")

    def executable(command, **kwargs):
        if command == ["codex", "--version"]:
            return "codex-cli " + cfg["agent"]["version"]
        return '__GTOC_PROBE__{"cuda_available":false}'

    monkeypatch.setattr(bridge, "prepare_codex_model", missing_bundled_catalog)
    monkeypatch.setattr("gtoc_bench.bridge.subprocess.check_output", executable)
    bridge.prepare(cfg)
    if native_auth:
        assert not catalog_checks and not bridge.stop.is_set()
        assert events[-1][0] == "ready"
        assert events[-1][1]["versions"]["codex"] == "codex-cli " + cfg["agent"]["version"]
    else:
        assert catalog_checks == [model] and bridge.stop.is_set()
        assert events[-1][0] == "fatal"


@pytest.mark.parametrize("advertised", ["max", "low", "different_model"])
def test_native_catalog_still_rejects_unadvertised_model_or_effort_before_inference(
    tmp_path, monkeypatch, advertised
):
    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    cfg["model"].update(id="gpt-6.1-terra", reasoning="max")
    run = tmp_path / "run"
    run.mkdir()
    budget = Budget(60)
    native = NativeCodex(cfg, RunStore(run), budget, "gtoc-test")
    calls = []

    class MetadataRPC:
        closed = False

        def call(self, method, params):
            calls.append(method)
            if method == "account/read":
                return {"account": {"type": "chatgpt", "email": "synthetic@example.invalid"}}
            if method == "model/list":
                return {
                    "data": [
                        {
                            "model": "other"
                            if advertised == "different_model"
                            else cfg["model"]["id"],
                            "supportedReasoningEfforts": [{"reasoningEffort": advertised}],
                        }
                    ],
                    "nextCursor": None,
                }
            assert method == "account/rateLimits/read"
            return {"ordinaryUsageAllowed": True}

        def close(self):
            self.closed = True

    rpc = MetadataRPC()
    monkeypatch.setattr(native, "connect", lambda: rpc)
    monkeypatch.setattr("gtoc_bench.codex_native.verify_binary", lambda: {"version": "0.164.0"})
    try:
        if advertised == "max":
            assert native.preflight()["auth_method"] == "codex_subscription"
            assert (run / "provider-model.json").is_file()
        else:
            with pytest.raises(ValueError, match="exact model/reasoning"):
                native.preflight()
            assert not (run / "provider-model.json").exists()
        assert rpc.closed and "turn/start" not in calls
        assert budget.started is None and budget.tokens == 0
    finally:
        native.close()


def test_native_environment_has_no_host_or_credential_transport():
    config = tomllib.loads(environment_config("gtoc-20261117-aabb"))
    assert config["include_local"] is False and config["default"] == "gtoc"
    (entry,) = config["environments"]
    assert entry["program"] == "docker"
    assert entry["args"][:5] == ["exec", "-i", "--user", "1000:1000", "--workdir"]
    assert "gtoc-20261117-aabb" in entry["args"]
    assert entry["args"][-4:] == ["codex", "exec-server", "--listen", "stdio"]
    # Native exec-server must preserve the validator/status and package proxy,
    # not just access a filesystem in the right container.
    assert "GTOC_ENDPOINT=http://127.0.0.1:8765" in entry["args"]
    assert "PIP_INDEX_URL=http://127.0.0.1:8765/packages/simple/" in entry["args"]
    assert "MPLCONFIGDIR=/workspace/.cache/matplotlib" in entry["args"]
    assert not any("auth.json" in arg or "docker.sock" in arg for arg in entry["args"])
    with pytest.raises(ValueError):
        environment_config("gtoc-safe;cat /private")


def test_native_env_never_inherits_keys_or_another_codex_home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "secret")
    monkeypatch.setenv("CODEX_HOME", "/personal")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://untrusted.invalid")
    _, env = profile_environment(tmp_path / "private", "test")
    assert env["CODEX_HOME"] == str(tmp_path / "private/test")
    assert not {"OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL"}.intersection(env)


def test_missing_or_changed_official_helper_fails_before_client_execution(tmp_path, monkeypatch):
    import hashlib

    from gtoc_bench import codex_host

    binary = tmp_path / "codex"
    binary.write_bytes(b"not executable")
    monkeypatch.setattr(codex_host, "binary_path", lambda: binary)
    with pytest.raises(ValueError, match="install-agent"):
        codex_host.verify_binary()
    helper = tmp_path / "codex-code-mode-host"
    helper.write_bytes(b"not executable either")
    (tmp_path / "verified-package.json").write_text(
        json.dumps(
            {
                "package_integrity": "test",
                "files": {
                    "codex": hashlib.sha256(binary.read_bytes()).hexdigest(),
                    "codex-code-mode-host": "wrong",
                },
            }
        )
    )
    with pytest.raises(ValueError, match="helper checksum"):
        codex_host.verify_binary()


def test_unprivileged_cli_preflight_refuses_inference_when_import_is_unreadable(
    tmp_path, monkeypatch
):
    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    run = tmp_path / "run"
    run.mkdir()
    budget = Budget(60)
    native = NativeCodex(cfg, RunStore(run), budget, "gtoc-test")
    calls = []

    def unreadable(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1, stdout="", stderr="PermissionError: cli.py")

    monkeypatch.setattr("gtoc_bench.codex_native.subprocess.run", unreadable)
    try:
        with pytest.raises(ValueError, match="cannot call the benchmark CLI"):
            native.executor_preflight()
        assert "1000:1000" in calls[0]
        assert calls[0][-3:] == ["/usr/local/bin/gtoc", "status", "--json"]
        assert "GTOC_ENDPOINT=http://127.0.0.1:8765" in calls[0]
        assert budget.started is None and native.rpc is None
        result = json.loads((run / "native-executor-preflight.json").read_text())
        assert result["status"] == "failed" and result["model_turns"] == 0
    finally:
        native.close()


def test_native_config_rejects_keys_gateways_and_other_harnesses(tmp_path):
    config = load_config(ROOT / "configs/codex-native.yaml")
    assert config["provider"]["auth_method"] == "codex_subscription"
    assert "base_url" not in config["provider"] and "timeouts" not in config["provider"]
    for change in [
        {"base_url": "https://api.openai.com/v1"},
        {"env_file": ".env"},
        {"api_key_variable": "API_KEY"},
    ]:
        wrong = copy.deepcopy(config)
        wrong["provider"].update(change)
        path = tmp_path / "config.json"
        path.write_text(json.dumps(wrong))
        with pytest.raises(ValueError, match="gateways"):
            load_config(path)


def usage_event(input_tokens, output_tokens, cached=0, reasoning=0):
    return {
        "turnId": "turn",
        "tokenUsage": {
            "total": {
                "inputTokens": input_tokens,
                "outputTokens": output_tokens,
                "cachedInputTokens": cached,
                "reasoningOutputTokens": reasoning,
            }
        },
    }


def test_restored_cumulative_tokens_do_not_bill_the_parent_twice(tmp_path):
    store, budget = RunStore(tmp_path), Budget(60, 120)
    budget.start()
    usage = CodexUsage({"model": {"id": "gpt-6.1-sol"}}, store, budget)
    usage.observe(usage_event(1000, 200, 800, 100))
    usage.active = True
    usage.observe(usage_event(1100, 220, 880, 110))
    usage.observe(usage_event(1100, 220, 880, 110))
    assert budget.tokens == 120 and budget.reason == "token_limit"
    assert usage.totals == {
        "input_tokens": 100,
        "output_tokens": 20,
        "cached_input_tokens": 80,
        "reasoning_tokens": 10,
    }
    events = [e for e in read_events(store.events_path) if e["type"] == "model_request_finished"]
    assert len(events) == 1 and events[0]["usage"]["source"] == "official_codex_cli"
    usage.unknown()
    usage.unknown()
    assert budget.unknown_requests == 1


def test_native_counter_regression_is_visible_and_stops_compute(tmp_path):
    budget = Budget(60)
    budget.start()
    store = RunStore(tmp_path)
    usage = CodexUsage({"model": {"id": "gpt-6.1-sol"}}, store, budget)
    usage.observe(usage_event(100, 20))
    usage.active = True
    usage.observe(usage_event(50, 10))
    assert budget.reason == "infrastructure_failure" and usage.status()["counter_regression"]
    assert budget.tokens == 0


def test_interactive_guard_supports_rpc_and_exits_when_control_closes(tmp_path):
    server = "import sys,json\nfor line in sys.stdin:\n v=json.loads(line)\n if 'id' in v: print(json.dumps({'id':v['id'],'result':{'echo':v['method']}}),flush=True)"
    rpc = CodexRPC([sys.executable, "-u", "-c", server], os.environ.copy(), tmp_path)
    try:
        assert rpc.call("ping", {}) == {"echo": "ping"}
        rpc.heartbeat()
    finally:
        rpc.close()
    assert rpc.process.poll() is not None and not rpc.thread.is_alive()


def test_native_start_refuses_a_local_executor_before_inference(tmp_path, monkeypatch):
    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    run = tmp_path / "run"
    run.mkdir()
    native = NativeCodex(cfg, RunStore(run), Budget(60), "gtoc-test")
    calls = []

    class FakeRPC:
        process = thread = None

        def call(self, method, params):
            calls.append(method)
            return {
                "model": cfg["model"]["id"],
                "reasoningEffort": "max",
                "serviceTier": None,
                "thread": {"id": "test", "environments": [{"environmentId": "local"}]},
            }

    monkeypatch.setattr(native, "connect", lambda *args: FakeRPC())
    try:
        with pytest.raises(ValueError, match="exclusive container"):
            native.start("do not execute", run)
        assert calls == ["thread/start"]
    finally:
        native.rpc = None
        native.close()


@pytest.mark.parametrize("turn_completed", [False, True])
def test_closed_native_transport_releases_pending_usage_for_next_trial(tmp_path, turn_completed):
    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    run = tmp_path / "run"
    run.mkdir()
    budget = Budget(60)
    budget.start()
    native = NativeCodex(cfg, RunStore(run), budget, "gtoc-test")

    class FakeRPC:
        def __init__(self):
            self.closed = False

        def call(self, method, params, timeout=None):
            assert method == "turn/interrupt"
            return {}

        def close(self):
            self.closed = True
            # A lost transport need not deliver a final turn/completed event.

    native.rpc = FakeRPC()
    native.running = native.usage.active = True
    native.usage.finished = turn_completed
    native.thread_id, native.turn_id = "thread", "turn"
    native.close()
    report = json.loads((run / "native-usage.json").read_text())
    assert native.rpc.closed
    assert report["pending_responses"] == 0
    assert budget.unknown_requests == (0 if turn_completed else 1)
    assert report["timeline_quality"] == ("reported" if turn_completed else "partial")


def test_live_response_ledger_counts_compaction_once_and_skips_restored_turn(tmp_path):
    from gtoc_bench.usage_recovery import recover_compactions

    cfg = load_config(ROOT / "configs/codex-native.yaml")
    cfg["provider"]["auth_dir"] = str(tmp_path / "private")
    run = tmp_path / "run"
    run.mkdir()
    budget = Budget(60)
    budget.start()
    native = NativeCodex(cfg, RunStore(run), budget, "gtoc-test")
    native.turn_id = "new"
    native.rollout = native.home / "responses.jsonl"

    def line(kind, payload, second):
        return (
            json.dumps(
                {"timestamp": f"2026-11-21T00:00:{second:02d}Z", "type": kind, "payload": payload}
            )
            + "\n"
        )

    def record(turn, rid, count, second):
        usage = {
            "input_tokens": count,
            "cached_input_tokens": 0,
            "output_tokens": 1,
            "reasoning_output_tokens": 0,
            "total_tokens": count + 1,
        }
        return line(
            "token_usage_record", {"turn_id": turn, "response_id": rid, "usage": usage}, second
        )

    compact = record("new", "compact", 100, 7)
    try:
        native.rollout.write_text(
            record("old", "inherited", 50, 1) + record("new", "a", 10, 5) + compact[:-3]
        )
        native.read_usage_records()
        assert budget.tokens == 11
        with native.rollout.open("a") as f:
            f.write(
                compact[-3:]
                + line("compacted", {}, 7)
                + record("new", "b", 20, 10)
                + record("new", "b", 20, 10)
            )
        native.read_usage_records()
        native.read_usage_records()
        assert budget.tokens == 133
        observed = [
            (
                {
                    "input_tokens": n,
                    "cached_input_tokens": 0,
                    "output_tokens": 1,
                    "reasoning_tokens": 0,
                },
                f"2026-11-21T00:00:{sec:02d}Z",
                sec,
                "new",
            )
            for n, sec in [(10, 5), (20, 10)]
        ]
        extras = recover_compactions(native.rollout, observed)
        assert [(t, r, u["input_tokens"]) for t, r, u in extras] == [(7, "compact", 100)]
        assert not recover_compactions(native.rollout, observed[:1])
    finally:
        native.rollout = None
        native.close()
