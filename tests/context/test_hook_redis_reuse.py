"""One hook process reaches the store through one client with short waits; gate shims share a few seconds of gate config."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.gates import modes
from scripts.storage.errors import LoginRefused, StoreSilent
from scripts.swarm import hook_process, hook_redis
from scripts.swarm.hook_redis import client as hook_client
from tests.store_double import StoreDouble, StoreServer

ENV = {
    "AGENTIHOOKS_SWARM": "demo",
    "AGENTIHOOKS_AGENT_NAME": "bob",
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:6399/0",
}


class Counted(StoreDouble):
    """A store client that counts the pings asked of it, and none a pipeline of it sends."""

    def __init__(self, server: StoreServer, pings: list[int]) -> None:
        super().__init__(server)
        self.pings = pings

    def ping(self) -> Any:
        self.pings.append(1)
        return super().ping()


class Refusing:
    """A store client whose ping raises the given error."""

    def __init__(self, error: Exception, pings: list[int]) -> None:
        self.error, self.pings = error, pings

    def ping(self) -> None:
        self.pings.append(1)
        raise self.error


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every client this process opened."""
    monkeypatch.setattr(hook_redis, "client", hook_client)
    monkeypatch.setattr(hook_redis, "_clients", {})
    monkeypatch.setattr(modes, "CACHE_S", 5.0)
    return []


@pytest.fixture
def pings() -> list[int]:
    return []


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, built: list[Any], pings: list[int]) -> Any:
    from scripts.swarm.store import RedisStore, SwarmConfig

    server = StoreServer()
    inner = StoreDouble(server)
    RedisStore(inner).create(SwarmConfig("demo", "/repo", max_eng=1, max_ci=0))
    RedisStore(inner).update("demo", gates={"watch": "off"})

    def follow() -> Counted:
        built.append(Counted(server, pings))
        return built[-1]

    monkeypatch.setattr(hook_process, "follow", follow)
    return inner


@pytest.mark.feature("hook-redis-reuse")
def test_one_hook_process_opens_one_store_client_and_pings_it_once(
    fake: Any, built: list[Any], pings: list[int]
) -> None:
    from hooks.context import inbox_delivery, swarm_heartbeat

    fake.set("probe", "1")
    assert swarm_heartbeat.beat("working", dict(ENV))
    swarm_heartbeat.report("opus", "high", dict(ENV))
    swarm_heartbeat.heard("hello", dict(ENV))
    inbox_delivery.pending_context("s1", dict(ENV))
    inbox_delivery.confirm_shown("s1", dict(ENV))
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "off"}
    assert len(built) == 1
    assert len(pings) == 1


@pytest.mark.feature("hooks-follow-the-records")
def test_the_hook_client_is_the_one_the_process_opened(fake: Any, built: list[Any]) -> None:
    first = hook_client(dict(ENV))
    assert first is built[0]
    assert hook_client(dict(ENV)) is first


@pytest.mark.feature("hook-redis-reuse")
def test_a_refused_login_is_kept_for_the_process(
    monkeypatch: pytest.MonkeyPatch, built: list[Any], pings: list[int]
) -> None:
    def follow() -> Refusing:
        built.append(Refusing(LoginRefused("the login was refused"), pings))
        return built[-1]

    monkeypatch.setattr(hook_process, "follow", follow)
    for _ in range(2):
        with pytest.raises(LoginRefused):
            hook_redis.client(dict(ENV))
    assert (len(built), len(pings)) == (1, 1)


@pytest.mark.feature("hook-redis-reuse")
def test_a_slow_store_costs_the_short_wait_once_per_process(
    monkeypatch: pytest.MonkeyPatch, built: list[Any], pings: list[int]
) -> None:
    from hooks.context import inbox_delivery, swarm_heartbeat

    def follow() -> Refusing:
        built.append(Refusing(StoreSilent("no answer in time"), pings))
        return built[-1]

    monkeypatch.setattr(hook_process, "follow", follow)
    for _ in range(2):
        with pytest.raises(StoreSilent):
            swarm_heartbeat.beat("working", dict(ENV))
        assert inbox_delivery.pending_context("s1", dict(ENV)) == ""
    assert modes.swarm_gates("demo", dict(ENV)) is None
    assert (len(built), len(pings)) == (1, 1)


@pytest.mark.feature("hook-redis-reuse")
def test_gate_shims_inside_the_cache_window_do_not_reach_the_store(
    fake: Any, built: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import RedisStore

    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "off"}
    monkeypatch.setattr(hook_redis, "_clients", {})
    RedisStore(fake).update("demo", gates={"watch": "enforce"})
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "off"}
    assert len(built) == 1
    monkeypatch.setattr(modes, "CACHE_S", 0)
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "enforce"}
    assert len(built) == 2


def cache_file(home: Path) -> Path:
    """Return where the gate mode cache for the demo swarm on ENV's Redis lives under an agentihooks home."""
    source = hashlib.sha256(ENV["AGENTIHOOKS_SWARM_REDIS_URL"].encode()).hexdigest()[:12]
    return home / "swarm" / "demo" / f"gate-modes-{source}.json"


@pytest.mark.feature("hook-redis-reuse")
def test_the_gate_cache_lives_under_the_agentihooks_home_named_by_swarm_and_redis(
    fake: Any, built: list[Any], tmp_path: Path
) -> None:
    modes.swarm_gates("demo", dict(ENV))
    assert json.loads(cache_file(Path.home() / ".agentihooks").read_text())["gates"] == {"watch": "off"}
    modes.swarm_gates("demo", {**ENV, "AGENTIHOOKS_HOME": str(tmp_path / "home")})
    assert json.loads(cache_file(tmp_path / "home").read_text())["gates"] == {"watch": "off"}


@pytest.mark.feature("hook-redis-reuse")
def test_the_gate_cache_holds_from_its_write_until_the_window_ends_and_is_rewritten(
    fake: Any, built: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import RedisStore

    clock = [100.0]
    monkeypatch.setattr(modes.time, "time", lambda: clock[0])
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "off"}
    RedisStore(fake).update("demo", gates={"watch": "enforce"})
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "off"}
    clock[0] = 100.0 + modes.CACHE_S
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "enforce"}
    RedisStore(fake).update("demo", gates={"watch": "observe"})
    assert modes.swarm_gates("demo", dict(ENV)) == {"watch": "enforce"}
