"""A look at every managed agent of a host reads the seat holders of a swarm once, not once for each agent."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import live_binding, runtime
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


def opened(*slugs: str) -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for slug in slugs:
        store.create(SwarmConfig(slug, ".", 60, 0, state="running"))
    return store


def managed(store: RedisStore, slug: str, count: int) -> list[AgentRecord]:
    return [
        store.start_execution(
            slug,
            replace(
                AgentRecord(store.next_name(slug, "eng"), "eng", f"t{number}", seat=f"eng-{number + 1}@{slug}"),
                harness="codex",
                transport=APP_SERVER_TRANSPORT,
                runtime_backend="local",
            ),
        )
        for number in range(count)
    ]


def counted(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    read = store.execution_occupants

    def occupants(slug: str) -> dict[str, AgentRecord]:
        asked.append(slug)
        return read(slug)

    monkeypatch.setattr(store, "execution_occupants", occupants)
    return asked


@pytest.mark.feature("live-names-read-seat-holders-once")
def test_one_look_at_eight_agents_of_two_swarms_reads_the_seat_holders_of_each_swarm_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = opened("one", "two")
    agents = [*managed(store, "one", 5), *managed(store, "two", 3)]
    asked = counted(store, monkeypatch)

    with live_binding.one_look():
        inside = [live_binding.transport(store, agent) for agent in agents]

    assert sorted(asked) == ["one", "two"]
    asked.clear()
    assert [live_binding.transport(store, agent) for agent in agents] == inside
    assert len(asked) == len(agents)


@pytest.mark.feature("live-names-read-seat-holders-once")
def test_a_look_that_ended_keeps_nothing_for_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    store = opened("one")
    [agent] = managed(store, "one", 1)
    asked = counted(store, monkeypatch)

    for _ in range(2):
        with live_binding.one_look():
            live_binding.transport(store, agent)
            live_binding.transport(store, agent)

    assert asked == ["one", "one"]


@pytest.mark.feature("live-names-read-seat-holders-once")
def test_the_live_names_of_a_host_look_at_all_its_managed_agents_in_one_look(monkeypatch: pytest.MonkeyPatch) -> None:
    store = opened("one")
    agents = managed(store, "one", 4)
    looks: list[bool] = []

    def transport(found: Any, agent: AgentRecord) -> None:
        looks.append(live_binding.OCCUPANTS.get() is not None)

    herdr = runtime.HerdrRuntime.__new__(runtime.HerdrRuntime)
    herdr.hive = SimpleNamespace(names=lambda: set())
    monkeypatch.setattr(herdr, "_managed_agents", lambda: {agent.name: agent for agent in agents})
    monkeypatch.setattr(runtime, "connect", lambda: store)
    monkeypatch.setattr(live_binding, "transport", transport)
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [])

    assert herdr.live_names() == set()
    assert looks == [True] * len(agents)
