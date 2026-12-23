"""Swarm config updates write only the fields they change, so a write landing between their read and write survives."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.store import RedisStore, SwarmConfig, _written
from tests.swarm.test_cli import env, run
from tests.swarm.test_delivery import FakeHerdr

_fixture = env


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig("sw", "/repo", 2, 1, "running"))
    return found


def interleaved(store: RedisStore, monkeypatch: pytest.MonkeyPatch, write: Callable[[], Any]) -> None:
    """Runs ``write`` once, just before the next config hash write, as a writer racing that write's read would."""
    hset = store.redis.hset
    pending = [write]

    def racing(name: str, *args: Any, **kwargs: Any) -> Any:
        if pending and name == store.key("sw", "config"):
            pending.pop()()
        return hset(name, *args, **kwargs)

    monkeypatch.setattr(store.redis, "hset", racing)


@pytest.mark.feature("swarm-settings-survive-concurrent-writes")
def test_a_cap_set_during_a_tick_state_write_keeps_the_cap(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    interleaved(store, monkeypatch, lambda: store.redis.hset(store.key("sw", "config"), "max_eng", "7"))
    store.update("sw", state="paused")
    assert (store.config("sw").max_eng, store.config("sw").state) == (7, "paused")


@pytest.mark.feature("swarm-settings-survive-concurrent-writes")
def test_two_updates_on_disjoint_fields_keep_both_values(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    interleaved(store, monkeypatch, lambda: store.update("sw", autonomy="assist"))
    store.update("sw", max_ci=4)
    assert (store.config("sw").autonomy, store.config("sw").max_ci) == ("assist", 4)


@pytest.mark.feature("swarm-settings-survive-concurrent-writes")
def test_an_update_writes_only_the_fields_it_changes(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[dict[str, str]] = []
    hset = store.redis.hset

    def recorded(key: str, *args: Any, mapping: dict[str, str] | None = None, **kwargs: Any) -> Any:
        written.append(dict(mapping or {}))
        return hset(key, *args, mapping=mapping, **kwargs)

    monkeypatch.setattr(store.redis, "hset", recorded)
    store.update("sw", max_eng=3)
    store.update("sw")
    assert written == [{"max_eng": "3", "caps_pinned": "True"}]


@pytest.mark.feature("swarm-settings-survive-concurrent-writes")
@pytest.mark.parametrize("field", ["lanes", "effort_min", "effort_max"])
def test_a_lane_or_effort_change_also_writes_both_effort_edges(field: str) -> None:
    config = SwarmConfig("sw", "/repo", 2, 1, "running")
    assert set(_written(config, {field: getattr(config, field)})) == {"lanes", "effort_min", "effort_max"}


@pytest.mark.feature("swarm-settings-survive-concurrent-writes")
def test_smoke_a_swarm_tab_write_during_swarm_set_survives_a_tick(
    env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, rt = env
    run("sw", "create", "--repo", "/repo")
    interleaved(store, monkeypatch, lambda: store.redis.hset(store.key("sw", "config"), "focus_weight", "70"))
    assert run("sw", "set", "autonomy=assist") == 0
    cli.run_tick(store, "sw", ledger, rt, FakeHerdr({}))
    assert (store.config("sw").autonomy, store.config("sw").focus_weight) == ("assist", 70)
