"""The rank pass computes away from the pass's one placement worker, so quota notice and dispatch seat place agents
while the rank computation is still running, and a synchronous child call kept on that worker blocks them."""

from collections.abc import Callable
from threading import Event

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Result
from scripts.tick.steps import budgets

pytestmark = pytest.mark.unit

SITE = ("rank pass", "quota notice", "dispatch seat")
WAIT_S = 10.0
RANK_S = 30.0
LANE_S = 40.0


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


def _site(monkeypatch: pytest.MonkeyPatch, placing_rank: bool | None) -> tuple[list[str], list[bool]]:
    registered = {step.name: step for wave in registry.waves() for step in wave}
    order: list[str] = []
    waited: list[bool] = []
    seated = Event()

    def rank(ctx: Context) -> Result:
        order.append("rank started")
        waited.append(seated.wait(WAIT_S))
        order.append("rank ended")
        return Result()

    def placed(name: str) -> Callable[[Context], Result]:
        def run(ctx: Context) -> Result:
            order.append(name)
            if name == "dispatch seat":
                seated.set()
            return Result()

        return run

    monkeypatch.setitem(registered["rank pass"].__dict__, "run", rank)
    if placing_rank is not None:
        monkeypatch.setitem(registered["rank pass"].__dict__, "placing", placing_rank)
    for name in SITE[1:]:
        monkeypatch.setitem(registered[name].__dict__, "run", placed(name))
    floored = budgets.floored
    monkeypatch.setattr(budgets, "floored", lambda name, floor_s: RANK_S if name == SITE[0] else floored(name, floor_s))
    with pool.running(workers=2, critical_s=LANE_S, slow_s=LANE_S):
        engine.run_graph((registered[name] for name in SITE), Context(View(), Deadline.after(LANE_S)))
    return order, waited


def _seated_while_rank_ran(order: list[str]) -> bool:
    return order.index("dispatch seat") < order.index("rank ended")


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_quota_notice_and_dispatch_seat_place_agents_while_the_rank_pass_computes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order, waited = _site(monkeypatch, None)
    assert waited == [True], f"rank held the placement worker until quota notice and dispatch seat could run: {order}"
    assert _seated_while_rank_ran(order)
    assert order.index("quota notice") < order.index("dispatch seat")


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_synchronous_child_call_kept_on_the_placement_worker_still_holds_quota_notice_and_dispatch_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order, waited = _site(monkeypatch, True)
    assert waited == [False]
    assert order[0] == "rank started"
    assert order.index("rank ended") < order.index("dispatch seat")
    assert not _seated_while_rank_ran(order)
