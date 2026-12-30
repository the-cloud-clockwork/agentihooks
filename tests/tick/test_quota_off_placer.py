from threading import Event

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Result


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("forced_placing", [False, True])
def test_quota_wait_frees_placement_but_keeps_dispatch_after_apply(
    monkeypatch: pytest.MonkeyPatch, forced_placing: bool
) -> None:
    registered = {step.name: step for wave in registry.waves() for step in wave}
    quota = registered["quota notice"]
    expert = registered["expert seats"]
    dispatch = registered["dispatch seat"]
    computing = Event()
    placed = Event()
    order: list[str] = []
    progress: list[bool] = []

    def compute(ctx: Context) -> Result:
        computing.set()
        if forced_placing:
            assert not placed.wait(0.5)
            progress.append(False)
        else:
            assert placed.wait(10.0)
            progress.append(True)
        order.append("quota applied")
        return Result()

    def independent(ctx: Context) -> Result:
        assert computing.wait(10.0)
        order.append("expert placed")
        placed.set()
        return Result()

    def dispatches(ctx: Context) -> Result:
        order.append("dispatched")
        return Result()

    monkeypatch.setitem(quota.__dict__, "run", compute)
    if forced_placing:
        monkeypatch.setitem(quota.__dict__, "placing", True)
        monkeypatch.setitem(quota.__dict__, "kept", True)
    monkeypatch.setitem(expert.__dict__, "run", independent)
    monkeypatch.setitem(expert.__dict__, "needs", frozenset())
    monkeypatch.setitem(dispatch.__dict__, "run", dispatches)
    with pool.running(workers=3, critical_s=30.0, slow_s=30.0):
        records = engine.run_graph((quota, expert, dispatch), Context(View(), Deadline.after(30.0)))

    assert progress == [not forced_placing]
    assert order.index("quota applied") < order.index("dispatched")
    assert {row.name: row.outcome for row in records} == dict.fromkeys(
        ("quota notice", "expert seats", "dispatch seat"), engine.OK
    )
