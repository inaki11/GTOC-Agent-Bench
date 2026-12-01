"""Bounded, one-at-a-time FIFO admission for the Antigravity agent.

Tickets are reserved by the controller reader, before worker scheduling. The
queue clock uses active experiment time, independently of provider retry clocks.
"""

import threading
import time
from collections import deque
from dataclasses import dataclass, field

DEFAULTS = {"max_pending_requests": 16, "wait_seconds": None}


def policy(config):
    if config["agent"]["id"] == "antigravity":
        return DEFAULTS | config.get("admission", {})
    return None


@dataclass
class Ticket:
    client_id: str
    sequence: int
    received: float
    active_received: float
    position: int
    cancelled: threading.Event = field(default_factory=threading.Event)
    rejection: str | None = None
    admitted: bool = False
    finished: bool = False


class ModelAdmission:
    def __init__(self, config, store, budget):
        self.settings = policy(config)
        self.store, self.budget = store, budget
        self.condition = threading.Condition()
        self.waiting = deque()
        self.tickets = {}
        self.active = None
        self.sequence = 0

    def reserve(self, client_id, route):
        with self.condition:
            self.sequence += 1
            ticket = Ticket(
                client_id,
                self.sequence,
                time.monotonic(),
                self.budget.timeline_elapsed(),
                len(self.waiting) + int(self.active is not None),
            )
            # Include the active ticket: at most N waiting workers plus one inference.
            if len(self.tickets) >= self.settings["max_pending_requests"] + 1:
                ticket.rejection = "local_model_queue_full"
            else:
                self.tickets[client_id] = ticket
                self.waiting.append(ticket)
            self.store.event(
                "model_request_received",
                client_request_id=client_id,
                route=route,
                admission_sequence=ticket.sequence,
                queue_position=ticket.position,
                policy="antigravity_fifo",
            )
            if ticket.position and not ticket.rejection:
                self.store.event(
                    "model_request_queued",
                    client_request_id=client_id,
                    admission_sequence=ticket.sequence,
                    queue_position=ticket.position,
                    active_client_request_id=self.active.client_id if self.active else None,
                )
            return ticket

    def wait(self, ticket, closing):
        with self.condition:
            while True:
                if ticket.rejection:
                    return ticket.rejection
                if closing.is_set() or not self.budget.check():
                    return "run_inactive"
                if ticket.cancelled.is_set():
                    return "client_disconnected"
                limit = self.settings["wait_seconds"]
                if (
                    limit is not None
                    and self.budget.timeline_elapsed() - ticket.active_received >= limit
                ):
                    return "local_model_queue_timeout"
                if self.active is None and self.waiting and self.waiting[0] is ticket:
                    self.waiting.popleft()
                    self.active, ticket.admitted = ticket, True
                    return None
                self.condition.wait(0.05)

    def cancel(self, client_id):
        with self.condition:
            ticket = self.tickets.get(client_id)
            if ticket is None:
                return False
            ticket.cancelled.set()
            if ticket in self.waiting:
                self.waiting.remove(ticket)
            self.condition.notify_all()
            return True

    def finish(self, ticket):
        with self.condition:
            ticket.finished = True
            if ticket in self.waiting:
                self.waiting.remove(ticket)
            self.tickets.pop(ticket.client_id, None)
            if self.active is ticket:
                self.active = None
            self.condition.notify_all()
