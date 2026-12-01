"""Released SDK integration with synthetic inference, including native session restore."""

import json
import os
import re
import shlex
import textwrap
import threading

import pytest
from fake_provider import FakeProvider

from gtoc_bench import ROOT
from gtoc_bench.audit import read_records
from gtoc_bench.config import load_config
from gtoc_bench.continuation import create_continuation, verify_seal
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import read_events

IMAGE = os.environ.get("GTOC_TEST_IMAGE")
pytestmark = [pytest.mark.docker, pytest.mark.skipif(not IMAGE, reason="GTOC_TEST_IMAGE required")]


def test_released_sdk_with_auxiliary_pressure_keeps_fifo_control_and_cancellation(tmp_path):
    """Real SDK + container bridge; auxiliary wire load is deliberately synthetic.

    The official harness executes a trusted test command which overlaps classifier
    requests with its next real model call. This avoids depending on undocumented
    SDK heuristics/timers to generate exactly seven concurrent requests.
    """
    control = repr((ROOT / "tests/fixtures/zero_mass.txt").read_text())
    script = textwrap.dedent("""\
        import concurrent.futures, http.client, json, threading, time
        from pathlib import Path
        from urllib.request import Request, urlopen
        endpoint = 'http://127.0.0.1:8765'
        def payload(marker):
            return json.dumps({'model':'gpt-6.1-sol','messages':[{'role':'system','content':
                'You are a classifier that determines if a terminal command is actively waiting for the user to type something into stdin. Answer YES or NO.'},
                {'role':'user','content':marker}], 'stream':False}).encode()
        def infer(i):
            request = Request(endpoint+'/v1/chat/completions', data=payload('synthetic-aux-'+str(i)),
                              headers={'Content-Type':'application/json'})
            with urlopen(request, timeout=90) as response:
                return json.load(response)
        def disconnect():
            connection = http.client.HTTPConnection('127.0.0.1',8765,timeout=30)
            connection.request('POST','/v1/chat/completions',payload('synthetic-cancelled-aux'),
                               {'Content-Type':'application/json'})
            time.sleep(.3)
            connection.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(infer,i) for i in range(6)]
            cancelled = threading.Thread(target=disconnect)
            cancelled.start()
            with urlopen(endpoint+'/status',timeout=15) as response:
                status=json.load(response)
            request=Request(endpoint+'/evaluate',data=CONTROL.encode(),method='POST')
            with urlopen(request,timeout=20) as response:
                verdict=json.load(response)
            Path('/workspace/pressure-control.json').write_text(json.dumps({'status':status,'verdict':verdict}))
            results=[future.result(timeout=90) for future in futures]
            cancelled.join()
        Path('/workspace/pressure-done').write_text(json.dumps(results))
    """).replace("CONTROL.encode()", control + ".encode()")
    release = threading.Event()
    observations = {"queued": 0, "status": False, "valid": False, "cancelled": False}
    lock = threading.Lock()
    main_calls = 0

    def chat(body, message):
        nonlocal main_calls
        if body.get("tools"):
            main_calls += 1
            if main_calls == 1:
                return message
        assert release.wait(45), "Model pressure starved control or lost cancellation"
        if body.get("tools") and main_calls == 2:
            # Let the fixture finish its in-flight auxiliaries before the harness
            # can finish the benchmark and exercise the global run cutoff.
            message["tool_calls"] = [
                {
                    "id": "call_wait_for_pressure",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps(
                            {
                                "CommandLine": "while [ ! -f /workspace/pressure-done ]; do sleep .05; done",
                                "Cwd": "/workspace",
                                "WaitMsBeforeAsync": 10000,
                                "toolSummary": "Synthetic completion",
                                "toolAction": "Waiting for fixture",
                            }
                        ),
                    },
                }
            ]
        return message

    provider = FakeProvider(
        tool_command="/opt/conda/bin/python -c " + shlex.quote(script),
        tool_wait_ms=100,
        chat_response=chat,
    )
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    key = tmp_path / "provider.env"
    key.write_text("TEST_API_KEY=synthetic-only\n")
    key.chmod(0o600)
    cfg["provider"] = {
        "id": "synthetic",
        "protocol": "chat_completions",
        "auth_method": "api_key",
        "api_key_variable": "TEST_API_KEY",
        "env_file": str(key),
        "base_url": provider.url,
    }
    cfg["environment"]["image"] = IMAGE
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["budget"] = {"wall_seconds": 180, "token_limit": None}
    # Much smaller than the deliberate queue wait. It must only govern provider retries.
    cfg["recovery"].update(clock_policy="continuous_wall", max_retry_wait_seconds=0.05)
    run = create_run(cfg, tmp_path / "results")
    runner = Runner(run, prompt="Execute the requested synthetic test and finish.")
    event = runner.store.event

    def record(kind, **data):
        result = event(kind, **data)
        with lock:
            if kind == "model_request_queued":
                observations["queued"] += 1
            if kind == "budget_observed":
                observations["status"] = True
            if kind == "submission_evaluated" and data["verdict"]["status"] == "valid":
                observations["valid"] = True
            if kind == "model_request_closed" and data["cause"] == "client_disconnected":
                observations["cancelled"] = True
            if observations["queued"] >= 7 and all(observations.values()):
                release.set()
        return result

    runner.store.event = record
    try:
        runner.run()
        summary = json.loads((run / "summary.json").read_text())
        assert summary["stop_reason"] == "agent_finished", summary
        assert release.is_set() and all(observations.values()), observations
        assert len(json.loads((run / "workspace/pressure-done").read_text())) == 6
        controls = json.loads((run / "workspace/pressure-control.json").read_text())
        assert controls["verdict"]["status"] == "valid"
        events = list(read_events(run / "events.jsonl"))
        admitted = [
            e["admission_sequence"] for e in events if e["type"] == "model_request_admitted"
        ]
        assert admitted == sorted(admitted) and len(admitted) == len(set(admitted))
        assert any(
            e["type"] == "model_request_admitted" and e["active_wait_seconds"] > 0.05
            for e in events
        )
        assert not any(
            e["type"] == "request_rejected" and e["reason"] != "client_disconnected" for e in events
        )
        cancellations = [
            e
            for e in events
            if e["type"] == "model_request_closed" and e["cause"] == "client_disconnected"
        ]
        assert len(cancellations) == 1
        if cancellations[0]["admitted"]:
            # Socket scheduling may make this the first active request rather
            # than a waiter. Either case must leave all six other calls intact.
            metadata = [
                json.loads(p.read_text()) for p in (run / "requests").glob("*/metadata.json")
            ]
            cancelled = next(
                m
                for m in metadata
                if m["client_request_id"] == cancellations[0]["client_request_id"]
            )
            assert (
                cancelled["cancelled"]
                and cancelled["cancellation"]["reason"] == "client_disconnected"
            )
            assert not cancelled["response_trace"]["complete"]
        else:
            # The SDK's main conversation contains the fixture's source code,
            # including this marker. Match the auxiliary request itself, not a
            # substring anywhere in an echoed shell script.
            assert not any(
                call["body"].get("messages")
                and call["body"]["messages"][-1].get("content") == "synthetic-cancelled-aux"
                for call in provider.calls
            )
        # The real SDK's second model call overlapped the auxiliary load.
        started = {
            e["client_request_id"]: e["admission_sequence"]
            for e in events
            if e["type"] == "model_request_admitted"
        }
        real_calls = [c for c in provider.calls if c["body"].get("tools")]
        assert len(real_calls) >= 2 and len(started) >= 8
        assert "model-admission.json" in verify_seal(run)["files"]
    finally:
        release.set()
        provider.close()


def test_released_sdk_records_terminal_reason_and_restores_same_conversation(tmp_path):
    command = "echo synthetic-resume-marker > /workspace/marker.txt"
    provider = FakeProvider(tool_command=command)
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    key = tmp_path / "provider.env"
    key.write_text("TEST_API_KEY=synthetic-only\n")
    key.chmod(0o600)
    cfg["provider"] = {
        "id": "synthetic",
        "protocol": "chat_completions",
        "auth_method": "api_key",
        "api_key_variable": "TEST_API_KEY",
        "env_file": str(key),
        "base_url": provider.url,
    }
    cfg["environment"]["image"] = IMAGE
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["budget"] = {"wall_seconds": 180, "token_limit": None}
    cfg["recovery"]["clock_policy"] = "continuous_wall"
    parent = create_run(cfg, tmp_path / "results")
    try:
        Runner(
            parent,
            prompt="Remember context-marker-argon-sdk-317. Execute the requested test and finish.",
        ).run()
        summary = json.loads((parent / "summary.json").read_text())
        assert summary["stop_reason"] == "agent_finished", summary
        assert (parent / "workspace/marker.txt").read_text().strip() == "synthetic-resume-marker"
        events = [
            r.get("native_event", {}) or {} for r in read_records(parent / "agent/transcript.jsonl")
        ]
        assert any(e["type"] == "sdk.stop_requested" for e in events)
        assert any(e["type"] == "session.turn_ended" and e["completed_response"] for e in events)
        assert not any(e["type"] == "session.recovery_requested" for e in events)
        checkpoint = json.loads((parent / "checkpoint.json").read_text())
        assert checkpoint["available"], checkpoint
        original_seal = (parent / "integrity.json").read_bytes()
        child = create_continuation(
            parent,
            cfg,
            tmp_path / "results",
            recovery_reason="Synthetic SDK session restoration test",
        )
        cutoff = len(provider.calls)
        Runner(child).run()
        after = json.loads((child / "summary.json").read_text())
        assert after["stop_reason"] == "agent_finished", after
        assert after["wall_seconds"] == summary["remaining_seconds"]
        assert after["cumulative_known_tokens"] == summary["known_tokens"] + after["known_tokens"]
        assert (
            json.loads((child / "checkpoint.json").read_text())["session_id"]
            == checkpoint["session_id"]
        )
        assert (parent / "integrity.json").read_bytes() == original_seal
        assert "context-marker-argon-sdk-317" in json.dumps(
            [c["body"] for c in provider.calls[cutoff:]]
        )
        assert provider.tool_sent  # No replay: this provider emits its command only once.
    finally:
        provider.close()


def test_released_sdk_task_cancellation_preserves_session_and_can_finish(tmp_path):
    """The native close-after-kill case may reconnect, never hang or replay tools."""
    state = {"calls": 0, "task": None}

    def chat(body, message):
        if not body.get("tools"):
            return {"role": "assistant", "content": "NO"}
        state["calls"] += 1
        if state["calls"] == 1:
            return message
        if state["calls"] == 2:
            output = "\n".join(
                str(m.get("content", "")) for m in body["messages"] if m.get("role") == "tool"
            )
            state["task"] = re.search(r"[a-zA-Z0-9]{32}/task-\d+", output).group()
            return {
                "role": "assistant",
                "content": "Cancel the fixture task.",
                "tool_calls": [
                    {
                        "id": "call_cancel_fixture",
                        "type": "function",
                        "function": {
                            "name": "manage_task",
                            "arguments": json.dumps(
                                {
                                    "Action": "kill",
                                    "TaskId": state["task"],
                                    "toolSummary": "Cancel synthetic task",
                                    "toolAction": "Cancelling fixture",
                                }
                            ),
                        },
                    }
                ],
            }
        return {"role": "assistant", "content": "Synthetic cancellation finished."}

    provider = FakeProvider(
        tool_command="sleep 45; touch /workspace/must-not-run", tool_wait_ms=100, chat_response=chat
    )
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    key = tmp_path / "provider.env"
    key.write_text("TEST_API_KEY=synthetic-only\n")
    key.chmod(0o600)
    cfg["provider"] = {
        "id": "synthetic",
        "protocol": "chat_completions",
        "auth_method": "api_key",
        "api_key_variable": "TEST_API_KEY",
        "env_file": str(key),
        "base_url": provider.url,
    }
    cfg["environment"]["image"] = IMAGE
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["budget"] = {"wall_seconds": 90, "token_limit": None}
    cfg["recovery"]["clock_policy"] = "continuous_wall"
    run = create_run(cfg, tmp_path)
    try:
        Runner(run, prompt="Execute the synthetic fixture, cancel its task and finish.").run()
        summary = json.loads((run / "summary.json").read_text())
        assert summary["stop_reason"] == "agent_finished", summary
        assert summary["remaining_seconds"] > 0
        assert state["task"] and not (run / "workspace/must-not-run").exists()
        events = [x.get("native_event") or {} for x in read_records(run / "agent/transcript.jsonl")]
        assert any(x.get("phase") == "send" and x["state"] == "completed" for x in events)
        recoveries = [x for x in events if x.get("type") == "session.recovery_requested"]
        assert len(recoveries) <= 2
        restored = [x for x in events if x.get("type") == "session.started"]
        assert len({x["conversation_id"] for x in restored}) == 1
        assert any(x.get("type") == "session.completed" for x in events)
        assert json.loads((run / "checkpoint.json").read_text())["available"]
        verify_seal(run)
    finally:
        provider.close()


def test_released_sdk_reconnects_after_native_harness_crash_without_replaying_tool(tmp_path):
    command = (
        "from pathlib import Path; import os,signal; "
        "p=Path('/workspace/side-effect-count'); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        "[os.kill(int(d.name),signal.SIGTERM) for d in Path('/proc').iterdir() "
        "if d.name.isdigit() and (d/'comm').exists() and (d/'comm').read_text().strip()=='localharness']"
    )
    provider = FakeProvider(tool_command="/opt/conda/bin/python -c " + shlex.quote(command))
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    key = tmp_path / "provider.env"
    key.write_text("TEST_API_KEY=synthetic-only\n")
    key.chmod(0o600)
    cfg["provider"] = {
        "id": "synthetic",
        "protocol": "chat_completions",
        "auth_method": "api_key",
        "api_key_variable": "TEST_API_KEY",
        "env_file": str(key),
        "base_url": provider.url,
    }
    cfg["environment"]["image"] = IMAGE
    cfg["hardware"].update(cpus=2, memory_gb=3, gpus="none")
    cfg["budget"] = {"wall_seconds": 90, "token_limit": None}
    cfg["recovery"]["clock_policy"] = "continuous_wall"
    run = create_run(cfg, tmp_path)
    try:
        Runner(
            run,
            prompt="Remember sdk-crash-context-marker-915; execute the synthetic fixture and finish.",
        ).run()
        summary = json.loads((run / "summary.json").read_text())
        assert summary["stop_reason"] == "agent_finished", summary
        assert (run / "workspace/side-effect-count").read_text() == "1"
        events = [x.get("native_event") or {} for x in read_records(run / "agent/transcript.jsonl")]
        sessions = [x for x in events if x.get("type") == "session.started"]
        assert len(sessions) >= 2 and len({x["conversation_id"] for x in sessions}) == 1
        recoveries = [x for x in events if x.get("type") == "session.recovery_requested"]
        assert 1 <= len(recoveries) <= 2 and any(x.get("mode") == "connection" for x in recoveries)
        assert "sdk-crash-context-marker-915" in json.dumps(provider.calls[-1]["body"])
        assert json.loads((run / "checkpoint.json").read_text())["available"]
    finally:
        provider.close()
