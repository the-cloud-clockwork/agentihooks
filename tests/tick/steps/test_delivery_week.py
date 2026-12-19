"""The delivery week tick step starts the detached weekly delivery report through the host port once it is due."""

from importlib import import_module
from typing import Any, cast

import pytest

from scripts.swarm import cli, delivery_week
from scripts.swarm.store import RedisStore
from scripts.tick.adapters.fakes import FakeHost, fake_tools
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline

NOW = 1_797_000_000_000
FEATURE = "swarm-weekly-delivery-metrics"


def _step() -> Any:
    import_module("scripts.tick.steps.delivery")
    from scripts.tick import registry

    return {step.name: step for step in registry.steps()}["delivery week"]


def _run(answer: object, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Any]:
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    tools = fake_tools()
    cast(FakeHost, tools.host).answers["run"] = answer
    values = {"tools": tools.for_effects(frozenset({"host"})), "deadline": Deadline.after(5), "slug": "sw", "box": {}}
    return _step().call(import_module("scripts.swarm.tick"), values.__getitem__), tools


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_delivery_week() -> None:
    """The delivery week step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        FEATURE,
        frozenset({"host"}),
    )


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_a_due_week_starts_the_report_and_a_kept_one_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lines, tools = _run(True, monkeypatch)
    assert lines == ["started the weekly delivery report"]
    assert [call.args for call in tools.host.calls] == [({"job": "delivery week", "now_ms": NOW},)]
    assert _run(False, monkeypatch)[0] == []


@pytest.mark.feature("swarm-weekly-delivery-metrics")
def test_the_host_job_starts_the_detached_computation_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    spawned: list[int] = []
    monkeypatch.setattr(delivery_week, "_spawn", lambda repo: spawned.append(1))
    host = local_host(store, "sw", {})
    assert host.run({"job": "delivery week", "now_ms": NOW}, deadline=Deadline.after(5)) is True
    assert host.run({"job": "delivery week", "now_ms": NOW}, deadline=Deadline.after(5)) is False
    assert spawned == [1]
