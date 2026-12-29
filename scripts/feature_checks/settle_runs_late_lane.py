from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import cast

from scripts.tick import engine, pool
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result, View


@dataclass
class Step:
    name: str
    action: Callable[[Context], Result]
    needs: frozenset[str] = frozenset()
    completing: bool = False
    group: str = "settle session check"
    lane: Lane = Lane("tick")
    budget_s: float = 5.0
    interval_s: float = 0.0
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""

    def run(self, ctx: Context) -> Result:
        return self.action(ctx)


def _read(_domain: Domain, _key: str) -> None:
    return None


def _played(dropped: bool) -> bool:
    called: list[str] = []
    view = cast(View, SimpleNamespace(read=_read))
    with pool.running(workers=1, critical_s=60.0, reserves={}) as current:

        def finish(_ctx: Context) -> Result:
            called.append("required")
            current.critical.expires_at = 0.0
            return Result()

        def complete(ctx: Context) -> Result:
            if 0.0 < ctx.deadline.live() <= 5.0:
                called.append("settle")
            return Result()

        steps = (
            Step("required", finish),
            Step("settle", complete, needs=frozenset({"required"}), completing=True),
        )
        if dropped:
            current.critical.expires_at = 0.0
        records = {row.name: row for row in engine.run_graph(steps, Context(view, Deadline.after(10.0)))}
    before, after = records.get("required"), records.get("settle")
    if before is None or after is None:
        return False
    if dropped:
        return before.skipped and after.skipped and not called
    return before.outcome == after.outcome == engine.OK and called == ["required", "settle"]


def check() -> bool:
    return all(_played(dropped) for dropped in (False, True))
