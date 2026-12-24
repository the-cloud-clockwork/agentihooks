"""The hold expiry tick step starts the detached 48 hour judgement of the registered holds through the host port."""

from importlib import import_module
from typing import Any, cast

import pytest

from scripts.swarm import cli, hold_expiry
from scripts.swarm.store import RedisStore
from scripts.tick.adapters.fakes import FakeHost, fake_tools
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline

NOW = 1_797_000_000_000
FEATURE = "swarm-fix-hold-metric-expiry"


def _step() -> Any:
    import_module("scripts.tick.steps.delivery")
    from scripts.tick import registry

    return {step.name: step for step in registry.steps()}["hold expiry"]


def _run(answer: object, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Any]:
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    tools = fake_tools()
    cast(FakeHost, tools.host).answers["run"] = answer
    values = {"tools": tools.for_effects(frozenset({"host"})), "deadline": Deadline.after(5), "slug": "sw", "box": {}}
    return _step().call(import_module("scripts.swarm.tick"), values.__getitem__), tools


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
def test_hold_expiry() -> None:
    """The hold expiry step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        FEATURE,
        frozenset({"host"}),
    )


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
def test_a_due_hold_starts_the_judgement(monkeypatch: pytest.MonkeyPatch) -> None:
    lines, tools = _run(True, monkeypatch)
    assert lines == ["started the hold expiry judgement"]
    assert [call.args for call in tools.host.calls] == [({"job": "hold expiry", "now_ms": NOW},)]
    assert _run(False, monkeypatch)[0] == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
def test_the_host_job_starts_nothing_once_every_hold_is_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    spawned: list[int] = []
    monkeypatch.setattr(hold_expiry, "_spawn", lambda repo: spawned.append(1))
    probe = hold_expiry.HoldSpec("probe", "median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)
    monkeypatch.setattr(hold_expiry, "HOLDS", {"probe": probe})
    for name in hold_expiry.HOLDS:
        judged = '{"metric": "median_hours_open", "status": "retired", "activated_ms": 0}'
        store.redis.set(f"{hold_expiry.KEY}:{name}", judged)
    host = local_host(store, "sw", {})
    assert host.run({"job": "hold expiry", "now_ms": NOW}, deadline=Deadline.after(5)) is False
    store.redis.delete(*(f"{hold_expiry.KEY}:{name}" for name in hold_expiry.HOLDS))
    assert host.run({"job": "hold expiry", "now_ms": NOW}, deadline=Deadline.after(5)) is True
    assert spawned == [1]
