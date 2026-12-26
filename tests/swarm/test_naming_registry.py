import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.swarm import name_state, naming

pytestmark = pytest.mark.unit


def test_the_registry_is_absent_without_a_redis_connection(monkeypatch):

    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: None)
    assert naming.registry() is None


def test_the_registry_reads_the_shared_connection(monkeypatch):

    client = object()
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: client)
    found = naming.registry()
    assert type(found) is naming.NameRegistry
    assert found.redis is client


class _Aliases:
    def __init__(self, failure=None):
        self.failure, self.reads = failure, []

    def get(self, key):
        self.reads.append(key)
        if self.failure is not None:
            raise self.failure
        return None

    def hget(self, key, field):
        return self.get(key)


def test_a_registered_slug_is_absent_without_a_registry(monkeypatch):

    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: None)
    assert naming.registered_slug("master@abcdef-0001") is None


def test_a_registered_slug_reads_the_alias_then_the_swarm(monkeypatch):

    client = _Aliases()
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: client)
    monkeypatch.setattr(naming.NameRegistry, "slug_of", lambda self, name: f"{name} in demo")
    assert naming.registered_slug("master@abcdef-0001") == "master@abcdef-0001 in demo"
    assert client.reads == [
        RedisStateStore(client, name_state.BUCKET).watch_key,
        naming.NameRegistry.key("alias", "master@abcdef-0001"),
    ]


def test_a_registered_slug_raises_a_failed_alias_read(monkeypatch):

    failure = OSError("alias read timed out")
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: _Aliases(failure))
    monkeypatch.setattr(naming.NameRegistry, "slug_of", lambda self, name: pytest.fail("slug_of swallows the failure"))
    with pytest.raises(OSError) as raised:
        naming.registered_slug("master@abcdef-0001")
    assert raised.value is failure
