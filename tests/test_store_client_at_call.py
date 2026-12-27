"""A module reaches the store client the store names when it is called, whatever stood there at its first import."""

import importlib.util
from typing import Any

import pytest

from scripts.swarm import store as swarm_store
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


def first_imported_while(monkeypatch: pytest.MonkeyPatch, name: str, stood: Any) -> Any:
    """A private copy of the module, run as its first import runs while a test stands in the store client."""
    monkeypatch.setattr(swarm_store, "redis_client", lambda environ=None: stood)
    spec = importlib.util.find_spec(name)
    assert spec is not None and spec.loader is not None
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    return copy


@pytest.fixture
def stores() -> tuple[Any, Any]:
    """The store that stood in at the first import, and the one the store names now."""
    return StoreDouble(), StoreDouble()


@pytest.mark.feature("store-client-at-call")
def test_the_terminal_connects_to_the_client_named_at_the_call(
    monkeypatch: pytest.MonkeyPatch, stores: tuple[Any, Any]
) -> None:
    earlier, current = stores
    copy = first_imported_while(monkeypatch, "scripts.swarm_v2.herdr.publications", earlier)
    monkeypatch.setattr(swarm_store, "redis_client", lambda environ=None: current)

    assert copy.connect({}).redis is current


@pytest.mark.feature("store-client-at-call")
def test_the_terminal_setup_lists_the_swarms_of_the_client_named_at_the_call(
    monkeypatch: pytest.MonkeyPatch, stores: tuple[Any, Any]
) -> None:
    def refused(environ: Any) -> Any:
        raise SwarmError("the hive transport refused")

    earlier, current = stores
    RedisStore(current).create(SwarmConfig("rig", "agentihooks", 1, 0))
    copy = first_imported_while(monkeypatch, "scripts.swarm_v2.herdr.operator_setup", earlier)
    monkeypatch.setattr(swarm_store, "redis_client", lambda environ=None: current)
    monkeypatch.setattr(copy.publications, "connect", refused)

    assert copy._swarms({}) == ["rig"]


@pytest.mark.feature("store-client-at-call")
@pytest.mark.parametrize(
    ("name", "reader", "argv"),
    [
        ("scripts.swarm_key", "read", ["agentihooks:swarm:rig:tick-lock"]),
        ("scripts.swarm.unread_keys", "run", []),
    ],
)
def test_a_store_command_opens_the_client_named_at_the_call(
    monkeypatch: pytest.MonkeyPatch, stores: tuple[Any, Any], name: str, reader: str, argv: list[str]
) -> None:
    def read(opened: Any, *asked: Any) -> Any:
        seen.append(opened)
        return {}

    earlier, current = stores
    seen: list[Any] = []
    copy = first_imported_while(monkeypatch, name, earlier)
    monkeypatch.setattr(swarm_store, "redis_client", lambda environ=None: current)
    monkeypatch.setattr(copy, reader, read)

    copy.main(argv)

    assert [opened is current for opened in seen] == [True]
