from collections.abc import Callable, Mapping
from math import isclose
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import fresh_proof, naming, ready
from scripts.tick.deadline import Deadline
from scripts.tick.steps import budgets, report


class Memory:
    def __init__(self) -> None:
        self.redis = self
        self.values: dict[str, str] = {}

    def key(self, slug: str, suffix: str) -> str:
        return f"{slug}:{suffix}"

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


def _unread(url: str) -> None:
    return None


def _invoke(function: Callable[..., list[str]], *args: Any) -> list[str]:
    return function(*args)


def _resumes() -> bool:
    now = [0.0]
    visited: list[str] = []
    store = Memory()
    slug = naming.build("engineer", "abc123", 1)
    rows = {name: {"id": name, "awaiting": fresh_proof.FRESH} for name in ("first", "second", "third")}

    def close(run: ready.Pass, rows: Mapping[str, dict[str, Any]], row: dict[str, Any], closed: set[str]) -> list[str]:
        now[0] += 2.0
        visited.append(row["id"])
        closed.add(row["id"])
        return []

    with patch.object(ready, "_close_fresh", close):
        for round_index, seconds in enumerate((0.0, 1.0, 1.0, 1.0, 1.0)):
            run = ready.Pass(store, slug, object(), _unread, _unread, 0)
            ready.merge_pass(run, rows, Deadline(now[0] + seconds, lambda: now[0]))
            if round_index == 0 and visited:
                return False
    return visited == list(rows) and not store.values


def _receives_deadline() -> bool:
    deadline = Deadline.after(1.0)
    received: list[Deadline | None] = []

    def merge(run: ready.Pass, rows: Mapping[str, dict[str, Any]], deadline: Deadline | None = None) -> list[str]:
        received.append(deadline)
        return []

    state: dict[str, Any] = {
        "store": object(),
        "slug": naming.build("engineer", "abc123", 1),
        "ledger": object(),
        "view": _unread,
        "rows": {},
        "config": SimpleNamespace(merge_groups=0),
        "deadline": deadline,
    }
    cli = SimpleNamespace(now_ms=lambda: 0, skip_refused=_invoke)
    with patch.object(ready, "merge_pass", merge), patch.object(report, "_reread", return_value=_unread):
        cast(Any, report)._merge_pass(cli, state.__getitem__)
    return received == [deadline]


def holds() -> bool:
    top = budgets.FLOORS["merge pass"].top_s
    walls = [700.0] * budgets.WINDOW
    capped = budgets.live_budget(walls, top)
    uncapped = budgets.live_budget(walls)
    return (
        top is not None
        and isclose(top, 60.0)
        and capped is not None
        and isclose(capped, top)
        and uncapped is not None
        and isclose(uncapped, 1050.0)
        and all(value.top_s is None for name, value in budgets.FLOORS.items() if name != "merge pass")
        and _resumes()
        and _receives_deadline()
    )
