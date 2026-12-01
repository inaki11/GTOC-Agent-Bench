"""Fair scheduling, isolated admission failures and reserved control capacity."""

import base64
import io
import json
import socket
import threading
from types import SimpleNamespace

import pytest
import yaml

from gtoc_bench import ROOT
from gtoc_bench.bridge import Bridge
from gtoc_bench.budget import Budget
from gtoc_bench.config import load_config
from gtoc_bench.gateway import Gateway
from gtoc_bench.runner import Runner, create_run
from gtoc_bench.storage import RunStore, read_events


def gateway_at(path, **settings):
    config = load_config(ROOT / "configs/antigravity-openai.yaml")
    config["admission"].update(settings)
    config["recovery"]["max_retry_wait_seconds"] = 0.001
    budget = Budget(30)
    budget.start()
    store = RunStore(path)
    store.clock = budget.timeline_elapsed
    return Gateway(config, "synthetic-only", store, budget)


def submit(gateway, ticket, replies=None):
    gateway.proxy(
        "/chat/completions",
        {},
        b"{}",
        lambda *args: replies.append(args) if replies is not None else None,
        client_request_id=ticket.client_id,
        admission=ticket,
    )


def test_fifo_uses_reception_order_even_when_workers_start_backwards(tmp_path, monkeypatch):
    gateway = gateway_at(tmp_path)
    tickets = [gateway.receive(str(i), "/chat/completions") for i in range(8)]
    admitted = []
    monkeypatch.setattr(gateway, "_proxy", lambda *args: admitted.append(args[4]))
    workers = [threading.Thread(target=submit, args=(gateway, t)) for t in tickets]
    try:
        for worker in reversed(workers):
            worker.start()
        for worker in workers:
            worker.join(3)
        assert all(not w.is_alive() for w in workers)
        assert admitted == [str(i) for i in range(8)]
        assert gateway.budget.reason is None
        events = list(read_events(tmp_path / "events.jsonl"))
        assert [
            e["admission_sequence"] for e in events if e["type"] == "model_request_admitted"
        ] == list(range(1, 9))
        assert len([e for e in events if e["type"] == "model_request_closed"]) == 8
    finally:
        gateway.cancel()
        for worker in workers:
            worker.join(2)
        gateway.close()


def test_bounded_queue_rejects_locally_and_cancelled_tickets_leave_fifo(tmp_path, monkeypatch):
    gateway = gateway_at(tmp_path, max_pending_requests=1)
    tickets = [gateway.receive(str(i), "/chat/completions") for i in range(3)]
    replies, admitted = [], []
    monkeypatch.setattr(gateway, "_proxy", lambda *args: admitted.append(args[4]))
    try:
        submit(gateway, tickets[2], replies)
        assert replies[0][0] == 429 and b"local_model_queue_full" in replies[0][2]
        gateway.cancel_request("0")
        submit(gateway, tickets[0], replies)
        submit(gateway, tickets[1], replies)
        assert admitted == ["1"] and gateway.budget.reason is None
        assert not gateway.admission.tickets and not gateway.admission.waiting
        events = list(read_events(tmp_path / "events.jsonl"))
        assert len([e for e in events if e["type"] == "model_request_received"]) == 3
        assert {e["reason"] for e in events if e["type"] == "request_rejected"} == {
            "client_disconnected",
            "local_model_queue_full",
        }
    finally:
        gateway.close()


def test_independent_admission_timeout_does_not_stop_healthy_run(tmp_path, monkeypatch):
    gateway = gateway_at(tmp_path, wait_seconds=0.08)
    first = gateway.receive("first", "/chat/completions")
    second = gateway.receive("second", "/chat/completions")
    replies = []
    try:
        submit(gateway, second, replies)
        assert replies[0][0] == 503 and b"local_model_queue_timeout" in replies[0][2]
        assert gateway.budget.check() and not gateway.closing.is_set()
        assert not (tmp_path / "provider-recovery.json").exists()
    finally:
        gateway.admission.finish(first)
        gateway.close()


def test_admission_deadline_excludes_only_confirmed_provider_pause(tmp_path, monkeypatch):
    gateway = gateway_at(tmp_path, wait_seconds=0.08)
    first = gateway.receive("first", "/chat/completions")
    second = gateway.receive("second", "/chat/completions")
    admitted = []
    monkeypatch.setattr(gateway, "_proxy", lambda *args: admitted.append(args[4]))
    worker = threading.Thread(target=submit, args=(gateway, second))
    gateway.budget.pause()
    try:
        worker.start()
        threading.Event().wait(0.12)
        assert worker.is_alive() and gateway.budget.reason is None
        gateway.budget.resume()
        gateway.admission.finish(first)
        worker.join(2)
        assert not worker.is_alive() and admitted == ["second"]
    finally:
        gateway.budget.resume()
        gateway.cancel()
        worker.join(2)
        gateway.close()


def test_cancelling_during_provider_recovery_resumes_budget_and_next_request(tmp_path):
    import httpx
    from test_provider_wait import PauseFixture, completed

    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    cfg["provider"]["protocol"] = "responses"
    cfg["recovery"].update(
        clock_policy="provider_wait", max_transient_retries=0, provider_retry_interval_seconds=5
    )
    calls = []

    def provider(request):
        calls.append(request)
        return (
            httpx.Response(503, json={"error": "synthetic outage"})
            if len(calls) == 1
            else completed(cfg["model"]["id"])
        )

    budget = Budget(30)
    budget.start()
    gateway = Gateway(
        cfg, "synthetic-only", RunStore(tmp_path), budget, transport=httpx.MockTransport(provider)
    )
    gateway.provider_wait = PauseFixture(budget)
    data = json.dumps({"model": cfg["model"]["id"], "stream": True}).encode()
    worker = threading.Thread(
        target=lambda: gateway.proxy(
            "/responses", {}, data, lambda *_: None, client_request_id="cancel-me"
        )
    )
    try:
        worker.start()
        assert gateway.provider_wait.entered.wait(2)
        gateway.cancel_request("cancel-me")
        worker.join(2)
        assert not worker.is_alive() and not gateway.provider_wait.suspended.is_set()
        assert budget.check() and budget.paused_at is None
        assert gateway.provider_recovery["state"] == "cancelled"
        responses = []
        gateway.proxy(
            "/responses", {}, data, lambda *args: responses.append(args), client_request_id="next"
        )
        assert len(calls) == 2 and responses and responses[0][0] == 200
        assert budget.reason is None
    finally:
        gateway.cancel()
        worker.join(2)
        gateway.close()


@pytest.mark.parametrize("reason", ["time_limit", "token_limit", "operator_cancelled"])
def test_global_budget_still_rejects_pending_fifo_requests(tmp_path, reason):
    gateway = gateway_at(tmp_path)
    first = gateway.receive("first", "/chat/completions")
    second = gateway.receive("second", "/chat/completions")
    replies = []
    gateway.budget.stop(reason)
    try:
        submit(gateway, second, replies)
        assert replies[0][0] == 503 and b"run_inactive" in replies[0][2]
        assert gateway.budget.reason == reason
    finally:
        gateway.admission.finish(first)
        gateway.close()


def test_control_and_evaluation_have_workers_when_model_queue_is_full(tmp_path, monkeypatch):
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    cfg["admission"]["max_pending_requests"] = 5
    runner = Runner(create_run(cfg, tmp_path))
    runner.budget.start()
    runner.gateway = Gateway(cfg, "synthetic-only", runner.store, runner.budget)
    entered, release, status, evaluated = (threading.Event() for _ in range(4))
    replies = []

    def upstream(*args):
        entered.set()
        release.wait(3)
        args[3](200, {}, b"{}", True)

    monkeypatch.setattr(runner.gateway, "_proxy", upstream)
    monkeypatch.setattr(runner, "status", runner.budget.status)
    monkeypatch.setattr(runner, "accept", lambda *_: {"status": "valid", "score": 0})

    def send(kind, **data):
        replies.append(data)
        if data["id"] == "status":
            status.set()
        if data["id"] == "evaluate":
            evaluated.set()

    runner.send = send

    def frame(identity, path, method="POST"):
        return {
            "id": identity,
            "method": method,
            "path": path,
            "headers": {},
            "body": base64.b64encode(b"{}").decode(),
        }

    try:
        for i in range(7):  # Six accepted, seventh rejected without occupying a worker.
            runner.dispatch(frame(str(i), "/v1/chat/completions"))
        assert entered.wait(2)
        runner.dispatch(frame("status", "/status", "GET"))
        runner.dispatch(frame("evaluate", "/evaluate"))
        assert status.wait(1) and evaluated.wait(1)
        assert not release.is_set() and runner.budget.reason is None
        assert next(r for r in replies if r["id"] == "6")["status"] == 429
    finally:
        release.set()
        runner.gateway.cancel()
        runner.model_pool.shutdown()
        runner.pool.shutdown()
        runner.gateway.close()


def test_bridge_reports_disconnect_without_any_response_headers():
    bridge = Bridge()
    bridge.config = {"agent": {"id": "antigravity"}, "problem": "gtoc12"}
    server, client = socket.socketpair()
    arrived, disconnected = threading.Event(), threading.Event()
    messages = []

    def send(kind, **data):
        messages.append((kind, data))
        (arrived if kind == "request" else disconnected).set()

    bridge.send = send
    handler = SimpleNamespace(
        headers={"Content-Length": "2"},
        command="POST",
        path="/v1/chat/completions",
        rfile=io.BytesIO(b"{}"),
        connection=server,
    )
    worker = threading.Thread(target=bridge.relay, args=(handler,))
    try:
        worker.start()
        assert arrived.wait(1)
        client.close()
        assert disconnected.wait(1)
        worker.join(1)
        assert not worker.is_alive() and not bridge.pending
        assert messages[0][1]["id"] == messages[1][1]["id"]
    finally:
        bridge.stop.set()
        server.close()
        client.close()
        worker.join(2)


def test_admission_is_agent_specific_and_validated(tmp_path):
    cfg = yaml.safe_load((ROOT / "configs/antigravity-openai.yaml").read_text())
    path = tmp_path / "config.yaml"
    for settings in [{"max_pending_requests": 65}, {"wait_seconds": 0}, {"wait_seconds": True}]:
        path.write_text(yaml.safe_dump(cfg | {"admission": settings}))
        with pytest.raises(ValueError):
            load_config(path)
    cfg = yaml.safe_load((ROOT / "configs/codex.yaml").read_text())
    path.write_text(yaml.safe_dump(cfg | {"admission": {}}))
    with pytest.raises(ValueError, match="Antigravity agent"):
        load_config(path)


def test_bad_frame_does_not_leave_a_fifo_ticket_behind(tmp_path):
    cfg = load_config(ROOT / "configs/antigravity-openai.yaml")
    runner = Runner(create_run(cfg, tmp_path))
    runner.budget.start()
    runner.gateway = Gateway(cfg, "synthetic-only", runner.store, runner.budget)
    runner.send = lambda *_args, **_kw: None
    ticket = runner.gateway.receive("bad", "/chat/completions")
    try:
        runner.handle({"id": "bad", "path": "/v1/chat/completions", "body": "!!!"}, ticket)
        assert ticket.finished and not runner.gateway.admission.tickets
        assert runner.budget.reason is None
    finally:
        runner.model_pool.shutdown()
        runner.pool.shutdown()
        runner.gateway.close()
