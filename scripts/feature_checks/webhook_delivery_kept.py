"""Live check that the answer of a GitHub delivery outlives the webhook receiver that gave it."""

import json
import secrets
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from typing import cast

SIGNED, UNSIGNED, HEAD = "signed", "unsigned", "a" * 40
ANSWERED_AT, READ_AT, TIMEOUT_S = 100.0, 101.0, 10


def kept() -> bool:
    """Whether a new delivery log on the same store finds the answer and time a stopped receiver gave a signed delivery,
    and nothing of an unsigned one."""
    from scripts.ci_lab.head_notice import signature
    from scripts.events import memory
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.hub import github_webhooks
    from scripts.hub.webhook_deliveries import DeliveryLog

    secret = secrets.token_bytes(16)
    body = json.dumps({"repository": {"full_name": "o/r"}, "after": HEAD}).encode()
    bus = cast(Bus, memory.open_bus(BusConfig()))

    def answer(delivery: str, signed: str) -> int:
        ingress = github_webhooks.Ingress(github_webhooks.LazyPulls(bus), secret)
        audit = DeliveryLog(bus, clock=lambda: ANSWERED_AT)
        with ThreadingHTTPServer(("127.0.0.1", 0), github_webhooks.handler(ingress, audit)) as server:
            server.timeout = TIMEOUT_S
            threading.Thread(target=server.handle_request, daemon=True).start()
            sender = HTTPConnection("127.0.0.1", server.server_port, timeout=TIMEOUT_S)
            try:
                headers = {"X-Github-Delivery": delivery, "X-Github-Event": "push", github_webhooks.SIGNATURE: signed}
                sender.request("POST", github_webhooks.PATH, body, headers)
                return sender.getresponse().status
            finally:
                sender.close()

    try:
        answers = answer(SIGNED, signature(secret, body)), answer(UNSIGNED, signature(b"other", body))
        restarted = DeliveryLog(bus, clock=lambda: READ_AT)
        found = restarted.find(SIGNED)
        return (
            answers == (200, 401)
            and found is not None
            and (found["event"], found["repository"], found["head"]) == ("push", "o/r", HEAD)
            and (found["answer"], found["time"]) == (200, ANSWERED_AT)
            and restarted.find(UNSIGNED) is None
        )
    finally:
        bus.close()
