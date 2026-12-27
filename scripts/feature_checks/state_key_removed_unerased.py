"""Live check that the installed code removes a state key without having the message server erase its storage block, and
still has a login record erased."""

import json
from types import SimpleNamespace
from typing import Any, cast


def _asked(store: str) -> list[dict[str, Any]]:
    """What the removal of one key of a store, played on a connection in memory, asks of the server."""
    from nats.js import JetStreamContext

    from scripts.events import nats
    from scripts.events.nats_state import ScopedStateStore

    stored = {"subject": "key", "seq": 7, "data": "", "time": "2026-01-01T00:00:00Z"}
    answers: dict[str, dict[str, Any]] = {"MSG.GET": {"message": stored}, "MSG.DELETE": {"success": True}}
    removed: list[dict[str, Any]] = []

    async def request(subject: str, payload: bytes = b"", timeout: float = 5) -> SimpleNamespace:
        call = subject.removeprefix("$JS.API.STREAM.").removesuffix(".probe")
        if call == "MSG.DELETE":
            removed.append(json.loads(payload))
        return SimpleNamespace(data=json.dumps(answers[call]).encode())

    loop = cast(Any, nats)._Loop()
    keys: Any = object.__new__(ScopedStateStore)
    keys._root = SimpleNamespace(_loop=loop, _js=JetStreamContext(cast(Any, SimpleNamespace(request=request))))
    keys._swarm, keys._bucket, keys._stream, keys._revision_base = "probe", store, "probe", 0
    try:
        keys.delete("key", 7)
    finally:
        loop.close()
    return removed


def marked() -> bool:
    """Whether only the removal of a login record asks the server for the erase."""
    from scripts.events.record_names import LOGIN_BUCKET

    return _asked("inbox") == [{"seq": 7, "no_erase": True}] and _asked(LOGIN_BUCKET) == [{"seq": 7}]
