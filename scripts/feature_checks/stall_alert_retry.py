"""Live check that the installed stall watchdog sends a refused alert again until it is accepted, prints one line for the
accepted one and never sends it a second time, over one alert held in memory and a stand in receiver."""

import contextlib
import io
import json
from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
MINUTE = 60_000
PULL = "https://github.com/o/r/pull/1"
ROW = {"task": "t1", "case": "green", "pr": PULL, "owner": "nobody", "minutes": 10, "action": "alert", "limit": 10}
ANSWERS = ["refused", "refused", "", ""]


def kept() -> bool:
    """Whether four passes over an alert refused twice send it three times, with one priority and one printed line."""
    from scripts.swarm import stall_watch

    rows = {"t1": json.dumps({**ROW, "at": 0, "item": "i1"})}
    store, ledger, sent = MagicMock(), MagicMock(), list[str]()

    def saved(_key: str, tid: str, raw: str) -> None:
        rows[tid] = raw

    def post(_url: str, _title: str, text: str, _environ: Any) -> str:
        sent.append(text)
        return ANSWERS[len(sent) - 1]

    store.redis.hgetall.side_effect = lambda _key: dict(rows)
    store.redis.hset.side_effect = saved
    printed = io.StringIO()
    held = {"t1": {"id": "t1", "state": "pr", "pr_url": PULL}}
    with (
        patch.object(stall_watch, "_open", return_value=True),
        patch.object(stall_watch.capacity, "read", return_value={}),
        patch.object(stall_watch.outage, "paused_ms", return_value=0),
        contextlib.redirect_stdout(printed),
    ):
        for minute in range(30, 30 + len(ANSWERS)):
            watch = stall_watch.Watch(
                store, SLUG, ledger, lambda _url: None, frozenset(), bool, list, minute * MINUTE, {}, post
            )
            stall_watch._escalate(watch, held, {})  # pyright: ignore[reportPrivateUsage]
    return len(sent) == 3 and ledger.priority.call_count == 1 and printed.getvalue().count("accepted") == 1
