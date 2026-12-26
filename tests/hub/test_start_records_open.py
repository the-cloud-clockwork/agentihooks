"""The bus open of the hub's start records read: one that gets no answer is a silent store, so the tick step that asked
is skipped and its pass goes on."""

from types import SimpleNamespace

import pytest
from nats import errors

from scripts.hub import reconciler
from scripts.storage.errors import StoreSilent
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe

pytestmark = pytest.mark.unit

SLUG = "fixture"
NOW = 1_800_000_000_000


@pytest.fixture(params=[errors.TimeoutError(), TimeoutError("nats: the connect handshake did not finish")])
def silent(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    """Return the store of a swarm with one working agent, on a bus whose open gets no answer."""
    from tests.store_double import StoreDouble

    def opening(config: object) -> None:
        raise request.param

    monkeypatch.setattr(reconciler, "BusConfig", SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="nats")))
    monkeypatch.setattr(reconciler, "open_bus", opening)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    store.put_agent(SLUG, AgentRecord("engineer-1", "eng", "t1"))
    return store


@pytest.mark.feature("hub-starts-silent-bus")
def test_a_bus_open_that_gets_no_answer_reads_as_a_silent_store(silent: RedisStore) -> None:
    with pytest.raises(StoreSilent, match="nats did not answer: nats: "):
        reconciler.legacy_agents(silent, SLUG)


@pytest.mark.feature("hub-starts-silent-bus")
def test_the_verify_step_is_skipped_when_the_bus_open_gets_no_answer(silent: RedisStore) -> None:
    assert observe.step_verify(SLUG, silent, None, None, {}, NOW) == [
        "skipped scripts.tick.steps.observe._verify: its Redis read timed out"
    ]
