"""The hive rollout halt tick step reads halted rollout leases through the host port and tells this swarm's master
through the inbox port, once per lease and holder."""

from importlib import import_module
from typing import Any, cast

import pytest

from scripts.tick import registry
from scripts.tick.adapters import host
from scripts.tick.adapters.fakes import Call, FakeHost, FakeInbox, fake_tools
from scripts.tick.deadline import Deadline

SLUG = "sw"
EFFECTS = frozenset({"host", "inbox"})


def _step() -> Any:
    import_module("scripts.tick.steps.hive_rollout_halt")
    return {step.name: step for step in registry.steps()}["hive rollout halt"]


@pytest.mark.feature("hive-rollout-halt-alert")
def test_hive_rollout_halt() -> None:
    """The hive rollout halt step registers in group wrapper events on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper events",
        "slow",
        "hive-rollout-halt-alert",
        frozenset({"host", "inbox"}),
    )


@pytest.mark.feature("hive-rollout-halt-alert")
def test_a_halted_lease_sends_one_master_fyi_naming_its_holder() -> None:
    tools = fake_tools()
    cast(FakeHost, tools.host).answers["run"] = [
        {"namespace": "default", "name": "agentihooks-hive-rollout", "holder": "swarm-hive-001/swarm-hive-001"}
    ]
    deadline = Deadline.after(5)
    values = {"tools": tools.for_effects(EFFECTS), "deadline": deadline, "slug": SLUG, "box": {}}
    lines = _step().call(import_module("scripts.swarm.tick"), values.__getitem__)
    assert lines == [
        "hive rollout halted: lease default/agentihooks-hive-rollout is still held by "
        "swarm-hive-001/swarm-hive-001 with no confirmed healthy release; fix that hive, then clear the lease "
        "before any later hive rolls"
    ]
    assert cast(FakeHost, tools.host).calls == [Call("run", ({"job": "hive rollout halts", "slug": SLUG},), deadline)]
    [sent] = cast(FakeInbox, tools.inbox).calls
    assert sent.operation == "send"
    assert sent.args[0] == f"master@{SLUG}"
    assert sent.args[1] == lines[0]
    assert sent.args[-1] == "8b89d3e522e8"
    assert not sent.args[-2]


@pytest.mark.feature("hive-rollout-halt-alert")
def test_no_halts_sends_nothing() -> None:
    tools = fake_tools()
    deadline = Deadline.after(5)
    values = {"tools": tools.for_effects(EFFECTS), "deadline": deadline, "slug": SLUG, "box": {}}
    assert _step().call(import_module("scripts.swarm.tick"), values.__getitem__) == []
    assert cast(FakeInbox, tools.inbox).calls == []


@pytest.mark.feature("hive-rollout-halt-alert")
def test_the_local_host_runs_the_hive_rollout_halts_job_for_its_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import rollout_halts

    calls: list[tuple[object, str, object]] = []
    monkeypatch.setattr(rollout_halts, "halted", lambda store, slug, environ: calls.append((store, slug, environ)))
    store = cast(Any, "store")
    environ = {"A": "1"}
    port = host.local_host(store, SLUG, environ)
    port.run({"job": "hive rollout halts"}, deadline=Deadline.after(5))
    assert calls == [(store, SLUG, environ)]
