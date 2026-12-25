"""The dispatch seat tick step holds while its swarm's panic is on and runs the dispatcher seat once panic clears."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.storage.errors import StoreSilent
from scripts.swarm import dispatch_seat
from scripts.tick.steps import common, masters

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-tick-panic-holds-spawn")
def test_dispatch_seat() -> None:
    """Dispatch seat runs no dispatcher seat call while panic holds and runs it once panic clears."""
    calls: list[tuple[Any, ...]] = []
    panic: list[object] = ["halted"]
    fake = SimpleNamespace(
        PLACING=nullcontext(),
        panic=SimpleNamespace(state=lambda store, slug: panic[0] if slug == "sw" else None),
        skip_dropped=lambda function, *args: calls.append((function, *args)) or ["dispatched"],
    )
    state: dict[str, Any] = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": "store",
        "runtime": "runtime",
        "doc": "doc",
        "now_ms": 7,
        "sleeping": True,
        "box": {},
    }
    step = next(step for step in masters.STEPS if step.name == "dispatch seat")
    assert step.call(fake, state.get) == []
    assert calls == []
    assert masters.RAISED not in state["box"]
    panic[0] = None
    assert step.call(fake, state.get) == ["dispatched"]
    assert calls == [(dispatch_seat.run, "sw", state["config"], "store", "runtime", "doc", 7, None)]
    state["box"]["sleeping"] = True
    assert step.call(fake, state.get) == ["dispatched"]
    assert calls[1][-1] is True


@pytest.mark.feature("dispatch-seat-second-try")
def test_dispatch_seat_runs_again_when_the_store_gave_its_first_run_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[tuple[Any, ...]] = []

    def silent_once(*args: Any) -> list[str]:
        runs.append(args)
        if len(runs) == 1:
            raise StoreSilent("nats did not answer: nats: timeout")
        return ["dispatched"]

    monkeypatch.setattr(dispatch_seat, "run", silent_once)
    state: dict[str, Any] = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": "store",
        "runtime": "runtime",
        "doc": "doc",
        "now_ms": 7,
        "box": {},
    }
    fake = SimpleNamespace(
        PLACING=nullcontext(),
        panic=SimpleNamespace(state=lambda store, slug: None),
        skip_dropped=common.skip_dropped,
        skip_refused=common.skip_refused,
    )
    step = next(step for step in masters.STEPS if step.name == "dispatch seat")
    assert step.call(fake, state.get) == ["dispatched"]
    assert runs == [("sw", state["config"], "store", "runtime", "doc", 7, None)] * 2
    assert masters.RAISED not in state["box"]
