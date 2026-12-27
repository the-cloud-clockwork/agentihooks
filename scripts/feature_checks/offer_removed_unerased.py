"""Live check that the installed hub removes a waiting offer without having the message server erase its storage block."""

import base64
import json
from types import SimpleNamespace
from typing import Any, cast


def marked() -> bool:
    """Whether the delete of one waiting offer, played on a connection in memory, tells the server not to erase it."""
    from nats.js import JetStreamContext

    from scripts.events import nats
    from scripts.events.envelope import Envelope

    offer = Envelope(
        id="ready:probe:task:0",
        type="task.ready",
        swarm="probe",
        entity="task",
        key="task",
        version=0,
        time=0,
        author="readiness",
        data={"lane": "eng"},
    )
    state = {"messages": 1, "bytes": 1, "first_seq": 7, "last_seq": 7, "consumer_count": 1}
    data = base64.b64encode(offer.encode()).decode()
    stored = {"subject": "work", "seq": 7, "data": data, "time": "2026-01-01T00:00:00Z"}
    answers: dict[str, dict[str, Any]] = {
        "STREAM.INFO": {"config": {"name": "line"}, "state": state},
        "STREAM.MSG.GET": {"message": stored},
        "STREAM.MSG.DELETE": {"success": True},
    }
    removed: list[dict[str, Any]] = []

    async def request(subject: str, payload: bytes = b"", timeout: float = 5) -> SimpleNamespace:
        call = subject.removeprefix("$JS.API.").removesuffix(".line")
        if call == "STREAM.MSG.DELETE":
            removed.append(json.loads(payload))
        return SimpleNamespace(data=json.dumps(answers[call]).encode())

    def waiting(event: Envelope) -> bool:
        return event == offer

    queue: Any = object.__new__(nats.NatsWorkQueue)
    queue._loop = cast(Any, nats)._Loop()
    try:
        queue._stream = "line"
        queue._js = JetStreamContext(cast(Any, SimpleNamespace(request=request)))
        taken_off = queue.withdraw(waiting)
    finally:
        queue._loop.close()
    return taken_off == 1 and removed == [{"seq": 7, "no_erase": True}]
