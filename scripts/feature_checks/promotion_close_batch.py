"""Fresh session check that a green dev run closes many red promotion tasks in bounded passes, one write a batch."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import fixer_pin, ledger_client, promotion_watch

TASKS = 120


def bounded() -> bool:
    """Whether passes of at most fifty tasks close every task once, each pass with one close and one comment write."""
    watch = cast(Any, promotion_watch)
    tasks = [{"id": f"promo-1-{n}", "title": "Promotion red: helm", "state": "open"} for n in range(TASKS)]
    last = {"id": 2, "html_url": "https://example.com/2"}
    closed: list[str] = []
    writes: list[int] = []
    passes: list[int] = []

    def call(_client: Any, _slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        writes.append(len(ops))
        ids = [op["item"].removeprefix("tasks/") for op in ops if op["op"] == "task_update"]
        closed.extend(ids)
        return {"tasks": [{"id": task_id, "state": "done"} for task_id in ids]}

    def read(_url: str, _jq: str, _pages: tuple[str, ...]) -> list[dict[str, Any]]:
        return []

    pins = fixer_pin.Pins("a" * 40, "https://example.com", read)
    with patch.object(ledger_client.LedgerClient, "_call", call):
        waiting = True
        while waiting and len(passes) < TASKS:
            found = watch._green(
                "probe", ledger_client.LedgerClient(), {"tasks": tasks}, last, pins, set(closed), watch.CLOSE_BATCH
            )
            passes.append(len(found.tried))
            waiting = bool(found.waiting)
    return passes == [50, 50, 20] and writes == [50, 50, 50, 50, 20, 20] and closed == [task["id"] for task in tasks]
