"""Small stdio client for the pinned official Codex app-server, guarded by heartbeat."""

import base64
import json
import queue
import subprocess
import sys
import threading
import time


class CodexRPC:
    def __init__(self, command, env, cwd, notify=None, stderr=None):
        self.notify = notify or (lambda _: None)
        self.stderr = stderr or (lambda _: None)
        self.lock = threading.RLock()
        self.pending = {}
        self.sequence = 0
        self.closed = False
        self.process = subprocess.Popen(
            [sys.executable, "-m", "gtoc_bench.native_guard"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.process.stdin.write(
            (
                json.dumps({"command": command, "env": env, "cwd": str(cwd), "interactive": True})
                + "\n"
            ).encode()
        )
        self.process.stdin.flush()
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def read(self):
        pending = b""
        try:
            for line in self.process.stdout:
                frame = json.loads(line)
                if frame["type"] == "agent_exit":
                    break
                data = base64.b64decode(frame["body"], validate=True)
                if frame["channel"] == "stderr":
                    self.stderr(data)
                    continue
                pending += data
                if len(pending) > 64 * 1024**2:
                    raise ValueError("Oversized Codex RPC message")
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    message = json.loads(raw)
                    if "id" in message and "method" not in message:
                        with self.lock:
                            waiter = self.pending.get(message["id"])
                        if waiter is not None:
                            waiter.put(message)
                    elif "id" in message:
                        # This unattended harness never grants new host access or approvals.
                        self.send(
                            {
                                "id": message["id"],
                                "error": {
                                    "code": -32601,
                                    "message": "Interactive request unavailable in this benchmark",
                                },
                            }
                        )
                    else:
                        self.notify(message)
        except (ValueError, OSError, KeyError) as exc:
            self.notify({"method": "gtoc/rpcError", "params": {"error": str(exc)}})
        finally:
            with self.lock:
                for waiter in self.pending.values():
                    waiter.put({"error": {"message": "Codex app-server transport closed"}})
            if not self.closed:
                self.notify({"method": "gtoc/processExited", "params": {}})

    def send(self, value):
        with self.lock:
            if self.closed or self.process.poll() is not None:
                raise RuntimeError("Codex app-server is closed")
            self.process.stdin.write(
                (
                    json.dumps(
                        {
                            "type": "stdin",
                            "body": base64.b64encode((json.dumps(value) + "\n").encode()).decode(),
                        }
                    )
                    + "\n"
                ).encode()
            )
            self.process.stdin.flush()

    def heartbeat(self):
        with self.lock:
            if not self.closed and self.process.poll() is None:
                self.process.stdin.write(b"heartbeat\n")
                self.process.stdin.flush()

    def call(self, method, params, timeout=60):
        with self.lock:
            self.sequence += 1
            identifier = self.sequence
            waiter = self.pending[identifier] = queue.Queue()
            self.send({"id": identifier, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    response = waiter.get(timeout=min(1, max(0.001, deadline - time.monotonic())))
                    break
                except queue.Empty:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Codex RPC timed out: " + method) from None
                    self.heartbeat()
            if "error" in response:
                raise ValueError("Codex RPC " + method + ": " + str(response["error"]))
            return response["result"]
        finally:
            with self.lock:
                self.pending.pop(identifier, None)

    def initialize(self):
        self.call(
            "initialize",
            {
                "clientInfo": {"name": "gtoc-bench", "title": "GTOC-Bench", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        self.send({"method": "initialized", "params": {}})

    def close(self):
        with self.lock:
            self.closed = True
            if not self.process.stdin.closed:
                self.process.stdin.close()
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=10)
        self.thread.join(timeout=5)
