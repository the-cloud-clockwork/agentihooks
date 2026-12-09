import subprocess
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm.store import RedisStore
from scripts.tick import engine, pool
from scripts.tick.step import Context, Result
from scripts.tick.steps import masters
from tests.tick.test_placement_worker import GROUP, Step, _ctx

MASTER_TICK_SPAWN = True


@pytest.mark.feature("tick-master-launch-detached")
def test_tick_master(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    import fakeredis

    from scripts.swarm import master_tick_launch

    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", tmp_path)

    release, launched, following = Event(), Event(), Event()
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def held(*args: Any, **kwargs: Any) -> list[str]:
        launched.set()
        assert release.wait(10), "the next placing step was held behind the master launch"
        return ["master launch completed"]

    def detached(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((argv, kwargs))
        launched.set()
        return SimpleNamespace(pid=4321)

    def run(*args: Any) -> list[str]:
        return args[5]()

    monkeypatch.setattr(subprocess, "Popen", detached)
    monkeypatch.setattr(masters.SEAT.tick_master, "run", run)
    fake = SimpleNamespace(_master=held, skip_refused=lambda action, *args: action(*args))
    values = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": RedisStore(fakeredis.FakeRedis(decode_responses=True)),
        "ledger": None,
        "runtime": SimpleNamespace(),
        "now_ms": 1,
        "doc": {},
    }

    def master(ctx: Context) -> Result:
        masters._tick_master(fake, values.__getitem__)
        return Result()

    def next_placement(ctx: Context) -> Result:
        assert launched.is_set()
        following.set()
        release.set()
        return Result()

    steps = (
        Step("tick master", master, GROUP, placing=True, kept=True, budget_s=0.5),
        Step("next placement", next_placement, GROUP, placing=True, needs=frozenset({"tick master"})),
    )
    try:
        with pool.running(workers=1, critical_s=1, slow_s=1):
            rows = engine.run_group(GROUP, _ctx(), steps)
        assert {row.name: row.outcome for row in rows} == {step.name: engine.OK for step in steps}
        assert following.is_set()
        assert len(calls) == 1
        assert calls[0][1]["start_new_session"] is True
    finally:
        release.set()


@pytest.mark.feature("tick-master-launch-detached")
def test_a_stopping_tick_uses_the_original_master_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from scripts.swarm import master_tick_launch

    launch = Mock(return_value=["master stopped"])
    detached = Mock(side_effect=AssertionError("stopping must use the original master lifecycle"))
    monkeypatch.setattr(master_tick_launch, "start", detached)
    monkeypatch.setattr(masters.SEAT.tick_master, "run", lambda *args: args[5]())
    fake = SimpleNamespace(_master=launch, skip_refused=lambda action, *args: action(*args))
    values = {
        "slug": "sw",
        "config": SimpleNamespace(state="stopping"),
        "store": object(),
        "ledger": object(),
        "runtime": object(),
        "now_ms": 1,
        "doc": {},
    }
    assert masters._tick_master(fake, values.__getitem__) == ["master stopped"]
    launch.assert_called_once_with("sw", values["config"], values["store"], values["runtime"], 1)
    detached.assert_not_called()
