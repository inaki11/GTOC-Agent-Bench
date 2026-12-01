import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from gtoc_bench import ROOT
from gtoc_bench.agents import launch_spec
from gtoc_bench.config import load_config, public_config
from gtoc_bench.continuation import checkpoint_report, create_continuation, open_regular
from gtoc_bench.observation import workspace_inventory
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import RunStore, write_json
from gtoc_bench.validator import verify_materials


def parent_run(tmp_path):
    config = load_config(ROOT / "configs/codex.yaml")
    config["budget"] = {"wall_seconds": 100, "token_limit": 1000}
    run = create_run(config, tmp_path)
    session = str(uuid.uuid4())
    store = RunStore(run)
    store.write(
        "manifest.json",
        {
            "config": public_config(config),
            "configuration_id": "fake-id",
            "problem": verify_materials(),
        },
    )
    store.write(
        "summary.json",
        {
            "run_id": run.name,
            "state": "interrupted",
            "best_score": 123.4,
            "elapsed_seconds": 30,
            "remaining_seconds": 70,
            "known_tokens": 400,
            "unknown_usage_requests": 1,
            "remaining_tokens": 600,
        },
    )
    store.append(
        "agent/transcript.jsonl",
        "agent_activity",
        native_event={"type": "thread.started", "thread_id": session},
    )
    store.write(
        "workspace/.codex/sessions/2026/rollout.jsonl",
        {
            "type": "session_meta",
            "payload": {
                "id": session,
                "timestamp": "2026-11-17T05:30:20Z",
                "cwd": "/workspace",
                "cli_version": config["agent"]["version"],
                "model_provider": "bench",
            },
        },
    )
    # A rollout is JSONL, unlike ordinary pretty-printed JSON artifacts.
    rollout = run / "workspace/.codex/sessions/2026/rollout.jsonl"
    rollout.write_text(json.dumps(json.loads(rollout.read_text())) + "\n")
    (run / "workspace/search.py").write_text("raise RuntimeError('must never execute on host')\n")
    (run / "workspace/.codex/config.toml").write_text("malicious-old-config = true\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("private file")
    (run / "workspace/external-link").symlink_to(outside)
    store.write("workspace-manifest.json", workspace_inventory(run / "workspace"))
    store.integrity()
    return run, config, session


def test_resume_preserves_parent_and_budget_without_executing_workspace(tmp_path):
    parent, config, session = parent_run(tmp_path)
    seal = (parent / "integrity.json").read_bytes()
    config["budget"] = {"wall_seconds": 99999, "token_limit": None}
    run = create_continuation(parent, config, tmp_path)
    restored = json.loads((run / "launch.json").read_text())
    assert restored["budget"] == {"wall_seconds": 70, "token_limit": 600}
    lineage = json.loads((run / "continuation.json").read_text())
    assert lineage["session_id"] == session and lineage["parent_run_id"] == parent.name
    assert lineage["prior_unknown_usage_requests"] == 1
    assert (run / "workspace/search.py").read_bytes() == (
        parent / "workspace/search.py"
    ).read_bytes()
    assert not (run / "workspace/external-link").exists()
    assert not (run / "workspace/.codex/config.toml").exists()
    assert (parent / "integrity.json").read_bytes() == seal
    runner = Runner(run)
    try:
        assert runner.status()["remaining_seconds"] == 70
        assert runner.status()["cumulative_known_tokens"] == 400
        assert runner.status()["cumulative_elapsed_seconds"] == 30
        assert runner.status()["best_score"] == 123.4
    finally:
        runner.pool.shutdown()
    command, _ = launch_spec(restored, str(run / "workspace"), session)
    assert command[:4] == ["codex", "exec", "resume", session]


def test_native_codex_auth_migration_is_explicit_and_preserves_budget(tmp_path):
    import copy

    parent, cfg, session = parent_run(tmp_path)
    manifest = json.loads((parent / "manifest.json").read_text())
    manifest["config"]["provider"] = {
        "id": "openai",
        "protocol": "responses",
        "auth_method": "chatgpt",
        "base_url": "https://api.openai.com/v1",
    }
    write_json(parent / "manifest.json", manifest)
    RunStore(parent).integrity()
    config = copy.deepcopy(cfg)
    config["provider"] = {
        "id": "openai",
        "protocol": "responses",
        "auth_method": "codex_subscription",
        "profile": "new",
    }
    with pytest.raises(ValueError, match="preserve provider"):
        create_continuation(parent, config, tmp_path)
    child = create_continuation(parent, config, tmp_path, native_codex_auth=True)
    lineage = json.loads((child / "continuation.json").read_text())
    assert lineage["session_id"] == session
    assert lineage["provider_changes"]["authentication_route"]["explicit_override"]
    assert json.loads((child / "launch.json").read_text())["budget"] == {
        "wall_seconds": 70,
        "token_limit": 600,
    }


def test_native_codex_checkpoint_survives_another_continuation(tmp_path):
    import hashlib

    from gtoc_bench.budget import Budget
    from gtoc_bench.codex_native import NativeCodex

    parent, config, session = parent_run(tmp_path)
    config["provider"] = {
        "id": "openai",
        "protocol": "responses",
        "auth_method": "codex_subscription",
        "profile": "new",
        "auth_dir": str(tmp_path / "private"),
    }
    manifest = json.loads((parent / "manifest.json").read_text())
    manifest["config"] = public_config(config)
    write_json(parent / "manifest.json", manifest)
    data = (parent / "workspace/.codex/sessions/2026/rollout.jsonl").read_bytes()
    target = parent / "native-client/session.jsonl"
    target.parent.mkdir()
    target.write_bytes(data)
    write_json(
        parent / "native-session.json",
        {
            "session_id": session,
            "session_file": "native-client/session.jsonl",
            "session_sha256": hashlib.sha256(data).hexdigest(),
            "session_location": "host",
            "credentials_included": False,
        },
    )
    RunStore(parent).integrity()
    child = create_continuation(parent, config, tmp_path)
    assert (child / "recovered-native-session.jsonl").read_bytes() == data
    native = NativeCodex(config, RunStore(child), Budget(70), "gtoc-test")
    try:
        imported = native.restored_session(child)
        assert imported.is_relative_to(native.home / "sessions")
        assert imported.name.startswith("rollout-") and imported.name.endswith(session + ".jsonl")
        assert imported.read_bytes() == data
        # A changed recovery artifact must fail before the official client starts.
        (child / "recovered-native-session.jsonl").write_bytes(data + b" ")
        with pytest.raises(ValueError, match="session changed"):
            native.restored_session(child)
    finally:
        native.close()


def test_resume_respects_the_sealed_provider_not_before_and_keeps_remaining_budget(tmp_path):
    parent, config, session = parent_run(tmp_path)
    earliest = datetime.now(UTC) + timedelta(seconds=302)
    recovery = {
        "schema_version": 1,
        "state": "interrupted",
        "outcome": "recovery_window_exhausted",
        "retry_after": {"seconds": 302, "source": "error.headers.retry-after", "value": "302"},
        "retry_not_before_utc": earliest.isoformat(),
    }
    write_json(parent / "provider-recovery.json", recovery)
    store = RunStore(parent)
    store.integrity()
    seal = json.loads((parent / "integrity.json").read_text())
    assert "provider-recovery.json" in seal["files"]
    with pytest.raises(ValueError, match="Provider Retry-After"):
        create_continuation(parent, config, tmp_path)
    recovery["retry_not_before_utc"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    write_json(parent / "provider-recovery.json", recovery)
    with pytest.raises(ValueError, match="Parent artifact changed"):
        create_continuation(parent, config, tmp_path)
    store.integrity()
    child = create_continuation(parent, config, tmp_path)
    lineage = json.loads((child / "continuation.json").read_text())
    restored = json.loads((child / "launch.json").read_text())
    assert lineage["session_id"] == session
    assert restored["budget"] == {"wall_seconds": 70, "token_limit": 600}


@pytest.mark.parametrize(
    "change", ["workspace", "sealed", "symlink", "model", "exhausted", "session"]
)
def test_resume_rejects_modified_or_incompatible_parent(tmp_path, change):
    run, config, _ = parent_run(tmp_path)
    if change == "workspace":
        (run / "workspace/search.py").write_text("changed")
    elif change == "sealed":
        (run / "summary.json").write_text("{}")
    elif change == "symlink":
        target = run / "workspace/search.py"
        target.unlink()
        target.symlink_to(tmp_path / "outside.txt")
    elif change == "model":
        config["model"]["reasoning"] = "low"
    elif change == "session":
        (run / "workspace/.codex/sessions/2026/rollout.jsonl").write_text("bad json")
    else:
        summary = json.loads((run / "summary.json").read_text())
        summary["remaining_tokens"] = 0
        write_json(run / "summary.json", summary)
        RunStore(run).integrity()
    with pytest.raises((ValueError, OSError)):
        create_continuation(run, config, tmp_path)


@pytest.mark.parametrize(
    "relative", ["../outside.txt", "/etc/passwd", "a/../outside.txt", "link/outside.txt"]
)
def test_safe_artifact_reader_rejects_escape(tmp_path, relative):
    (tmp_path / "link").symlink_to(tmp_path.parent, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        open_regular(tmp_path, relative)


def workspace_parent(tmp_path, agent):
    parent, _, _ = parent_run(tmp_path)
    name = "claude-subscription.yaml" if agent == "claude_code" else "swe-agent-chatgpt.yaml"
    config = load_config(ROOT / "configs" / name)
    config["budget"] = {"wall_seconds": 100, "token_limit": 1000}
    manifest = json.loads((parent / "manifest.json").read_text())
    manifest["config"] = public_config(config)
    write_json(parent / "manifest.json", manifest)
    RunStore(parent).integrity()
    return parent, config


@pytest.mark.parametrize("agent", ["claude_code", "swe_agent"])
def test_workspace_recovery_preserves_evidence_budget_and_history(tmp_path, agent):
    parent, config = workspace_parent(tmp_path, agent)
    before = (parent / "integrity.json").read_bytes()
    with pytest.raises(ValueError, match="Session continuation"):
        create_continuation(parent, config, tmp_path)
    child = create_continuation(parent, config, tmp_path, workspace_only=True)
    lineage = json.loads((child / "continuation.json").read_text())
    assert lineage["session_restored"] is False
    assert lineage["recovery_mode"] == "workspace_only"
    assert "session_id" not in lineage
    assert lineage["prior_known_tokens"] == 400
    assert lineage["inherited_best_score"] == 123.4
    config = json.loads((child / "launch.json").read_text())
    assert config["budget"] == {"wall_seconds": 70, "token_limit": 600}
    history = child / "workspace" / lineage["recovery_transcript"].removeprefix("/workspace/")
    assert history.read_bytes() == (parent / "agent/transcript.jsonl").read_bytes()
    assert (child / "workspace/search.py").read_bytes() == (
        parent / "workspace/search.py"
    ).read_bytes()
    assert (parent / "integrity.json").read_bytes() == before
    runner = Runner(child)
    try:
        assert runner.status()["best_score"] == 123.4
        assert runner.status()["remaining_seconds"] == 70
    finally:
        runner.pool.shutdown()


@pytest.mark.parametrize("changed", ["history", "workspace", "resources"])
@pytest.mark.parametrize("agent", ["claude_code", "swe_agent"])
def test_workspace_recovery_rejects_tampering_or_resource_changes(tmp_path, changed, agent):
    parent, config = workspace_parent(tmp_path, agent)
    if changed == "history":
        (parent / "agent/transcript.jsonl").write_text("changed\n")
    elif changed == "workspace":
        (parent / "workspace/search.py").write_text("changed\n")
    else:
        config["hardware"]["cpus"] = 1
    with pytest.raises(ValueError):
        create_continuation(parent, config, tmp_path, workspace_only=True)


def test_explicit_workspace_override_preserves_budget_parent_and_records_change(tmp_path):
    parent, config = workspace_parent(tmp_path, "claude_code")
    before = (parent / "integrity.json").read_bytes()
    previous_limit = config["hardware"]["workspace_gb"]
    config["hardware"]["workspace_gb"] = 16
    with pytest.raises(ValueError, match="hardware"):
        create_continuation(parent, config, tmp_path, workspace_only=True)
    child = create_continuation(parent, config, tmp_path, workspace_only=True, workspace_gb=16)
    restored = json.loads((child / "launch.json").read_text())
    lineage = json.loads((child / "continuation.json").read_text())
    assert restored["budget"] == {"wall_seconds": 70, "token_limit": 600}
    assert restored["hardware"]["workspace_gb"] == 16
    assert lineage["resource_changes"]["workspace_gb"] == {
        "before": previous_limit,
        "after": 16,
        "explicit_override": True,
    }
    assert not lineage["homogeneous_resources"]
    assert not lineage["independent_run"]
    assert (parent / "integrity.json").read_bytes() == before
    assert (child / "workspace/search.py").read_bytes() == (
        parent / "workspace/search.py"
    ).read_bytes()


def test_workspace_override_cannot_admit_a_checkpoint_that_already_exceeds_it(tmp_path):
    parent, config = workspace_parent(tmp_path, "claude_code")
    with pytest.raises(ValueError, match="Saved workspace exceeds"):
        create_continuation(parent, config, tmp_path, workspace_only=True, workspace_gb=1e-10)


def antigravity_parent(tmp_path):
    parent, _, _ = parent_run(tmp_path)
    config = load_config(ROOT / "configs/antigravity.yaml")
    config["budget"] = {"wall_seconds": 100, "token_limit": 1000}
    manifest = json.loads((parent / "manifest.json").read_text())
    manifest["config"] = public_config(config)
    write_json(parent / "manifest.json", manifest)
    session = uuid.uuid4().hex
    workspace = parent / "workspace"
    database = workspace / f"antigravity/{session}.db"
    database.parent.mkdir()
    # Opaque data only: the host must not open or deserialize SDK database contents.
    database.write_bytes(b"SQLite format 3\x00" + b"checkpoint handled inside container")
    transcript = workspace / f".antigravity/brain/{session}/.system_generated/logs/transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"message": "saved conversation"}\n')
    write_json(parent / "workspace-manifest.json", workspace_inventory(workspace))
    RunStore(parent).integrity()
    return parent, config, session


def test_antigravity_restores_native_checkpoint_and_remaining_budget(tmp_path):
    parent, config, session = antigravity_parent(tmp_path)
    assert checkpoint_report(parent)["session_id"] == session
    # Coordination ID may change; resource limits are preserved.
    config["hardware"]["concurrent_with"] = "another-explicitly-permitted-run"
    child = create_continuation(parent, config, tmp_path)
    restored = json.loads((child / "launch.json").read_text())
    assert restored["budget"] == {"wall_seconds": 70, "token_limit": 600}
    lineage = json.loads((child / "continuation.json").read_text())
    assert lineage["session_id"] == session
    assert lineage["session_format"] == "antigravity-sqlite"
    assert lineage["inherited_best_score"] == 123.4
    relative = f"workspace/antigravity/{session}.db"
    assert (child / relative).read_bytes() == (parent / relative).read_bytes()
    _, env = launch_spec(restored, str(child / "workspace"), session)
    assert env["GTOC_RESUME_SESSION"] == session


def test_completed_attempt_requires_explicit_recovery_and_preserves_original(tmp_path):
    parent, config, session = antigravity_parent(tmp_path)
    summary = json.loads((parent / "summary.json").read_text())
    summary.update(state="completed", stop_reason="agent_finished")
    write_json(parent / "summary.json", summary)
    RunStore(parent).integrity()
    original_summary = (parent / "summary.json").read_bytes()
    original_seal = (parent / "integrity.json").read_bytes()
    with pytest.raises(ValueError, match="Only a finalized"):
        create_continuation(parent, config, tmp_path)
    with pytest.raises(ValueError, match="nonempty"):
        create_continuation(parent, config, tmp_path, recovery_reason=" ")
    child = create_continuation(
        parent, config, tmp_path, recovery_reason="SDK ended without a final response"
    )
    lineage = json.loads((child / "continuation.json").read_text())
    assert lineage["session_id"] == session
    assert lineage["operator_recovery"]["reopened_completed_attempt"] is True
    assert lineage["operator_recovery"]["parent_stop_reason"] == "agent_finished"
    assert lineage["independent_run"] is False
    assert json.loads((child / "launch.json").read_text())["budget"]["wall_seconds"] == 70
    assert (parent / "summary.json").read_bytes() == original_summary
    assert (parent / "integrity.json").read_bytes() == original_seal


def test_explicit_time_extension_preserves_exhausted_checkpoint_and_accounting(tmp_path):
    parent, config, session = antigravity_parent(tmp_path)
    summary = json.loads((parent / "summary.json").read_text())
    summary.update(
        state="completed", stop_reason="time_limit", elapsed_seconds=100, remaining_seconds=0
    )
    write_json(parent / "summary.json", summary)
    RunStore(parent).integrity()
    original = (parent / "summary.json").read_bytes(), (parent / "integrity.json").read_bytes()
    with pytest.raises(ValueError):
        create_continuation(parent, config, tmp_path, recovery_reason="Technical recovery")
    with pytest.raises(ValueError, match="explicit recovery reason"):
        create_continuation(parent, config, tmp_path, additional_seconds=30)
    child = create_continuation(
        parent,
        config,
        tmp_path,
        additional_seconds=30,
        recovery_reason="Recover measured SDK downtime",
    )
    launch = json.loads((child / "launch.json").read_text())
    lineage = json.loads((child / "continuation.json").read_text())
    assert launch["budget"] == {"wall_seconds": 30, "token_limit": 600}
    assert lineage["original_budget"] == config["budget"]
    assert lineage["prior_elapsed_seconds"] == 100 and lineage["prior_known_tokens"] == 400
    assert lineage["session_id"] == session
    assert lineage["budget_extensions"][-1]["additional_seconds"] == 30
    assert lineage["excluded_from_standard_comparisons"] == "explicit_research_time_extension"
    assert original == (
        (parent / "summary.json").read_bytes(),
        (parent / "integrity.json").read_bytes(),
    )


def test_time_extension_does_not_replenish_exhausted_tokens(tmp_path):
    parent, config, _ = antigravity_parent(tmp_path)
    summary = json.loads((parent / "summary.json").read_text())
    summary.update(remaining_tokens=0)
    write_json(parent / "summary.json", summary)
    RunStore(parent).integrity()
    with pytest.raises(ValueError, match="exhausted"):
        create_continuation(
            parent, config, tmp_path, additional_seconds=30, recovery_reason="Technical recovery"
        )


@pytest.mark.parametrize("change", ["header", "transcript", "ambiguous", "resources"])
def test_antigravity_rejects_unusable_checkpoint_or_different_resources(tmp_path, change):
    parent, config, session = antigravity_parent(tmp_path)
    workspace = parent / "workspace"
    if change == "resources":
        config["hardware"]["cpus"] = 1
    elif change == "header":
        (workspace / f"antigravity/{session}.db").write_bytes(b"not a database")
    elif change == "transcript":
        (
            workspace / f".antigravity/brain/{session}/.system_generated/logs/transcript.jsonl"
        ).unlink()
    else:
        import shutil

        other = uuid.uuid4().hex
        shutil.copyfile(
            workspace / f"antigravity/{session}.db", workspace / f"antigravity/{other}.db"
        )
        shutil.copytree(
            workspace / f".antigravity/brain/{session}", workspace / f".antigravity/brain/{other}"
        )
    write_json(parent / "workspace-manifest.json", workspace_inventory(workspace))
    RunStore(parent).integrity()
    with pytest.raises(ValueError):
        create_continuation(parent, config, tmp_path)
