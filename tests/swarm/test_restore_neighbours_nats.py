"""What works beside a restore: a removal that lost its lease, the takers of the tick lock, the tick watcher, status."""

from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import cli, commands, controller, fencing, lease, rename, restore_parts, tick_heartbeat, tick_watch
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.swarm.test_restore_parts_nats import Saved, end_part_way, exported
from tests.swarm.test_restore_parts_nats import records as records
from tests.swarm.test_restore_parts_nats import saved as saved
from tests.swarm.test_restore_parts_nats import store as store
from tests.swarm.test_restore_parts_nats import url as url
from tests.swarm.test_snapshot import catalog as catalog
from tests.swarm.test_snapshot import everything

START = 1_800_000_000_000


@pytest.fixture
def half(records: RedisStore) -> str:
    """A listed swarm whose restore ended part way, and what every command says of it."""
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    end_part_way(records, exported(1)[0])
    return restore_parts.refusal(records, "sw")


@pytest.mark.feature("swarm-removal-lease")
@pytest.mark.parametrize("stalled", ["fencing", "deletes", "mail", "names"])
def test_a_removal_whose_lease_ended_leaves_the_swarm_that_was_restored_meanwhile(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, stalled: str
) -> None:
    state, held = exported(1)
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    places = {"mail": (exits, "forget_swarm"), "names": (store.names, "release")}
    place, name = places.get(stalled, (fencing, "write"))
    ready = getattr(place, name)

    def late(*args: Any) -> None:
        monkeypatch.setattr(place, name, ready)
        if stalled == "deletes":
            ready(*args)
        store.redis.delete(store.key("sw", restore_parts.RUNS))
        store.restore("sw", state)
        if stalled == "fencing":
            ready(*args)

    monkeypatch.setattr(place, name, late)
    with pytest.raises(SwarmError, match="lost its lease and stopped"):
        store.remove("sw")
    assert everything(store.redis) == held
    assert store.slugs() == ["sw"]


@pytest.mark.feature("swarm-removal-lease")
def test_a_restore_on_redis_ends_a_removal_that_still_holds_its_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    state, held = exported(1)
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    monkeypatch.setattr(exits, "forget_swarm", lambda *_: store.restore("sw", state))
    with pytest.raises(SwarmError, match="lost its lease and stopped"):
        store.remove("sw")
    assert everything(store.redis) == held


@pytest.mark.feature("swarm-removal-lease")
def test_a_removal_that_stopped_part_way_leaves_a_stopped_swarm_the_next_one_removes(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    with monkeypatch.context() as patch:
        patch.setattr(exits, "forget_swarm", lambda *_: store.redis.delete(store.key("sw", restore_parts.RUNS)))
        with pytest.raises(SwarmError, match="lost its lease and stopped"):
            store.remove("sw")
    assert (store.slugs(), store.config("sw").state) == (["sw"], "stopped")
    store.remove("sw")
    assert store.slugs() == []
    assert list(store.redis.scan_iter(match=store.key("sw", "*"))) == []


@pytest.mark.feature("swarm-removal-lease")
def test_list_names_a_swarm_without_a_config_and_remove_finishes_it(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for slug in ("other", "sw"):
        store.create(SwarmConfig(slug, "/repo", 1, 1))
    store.redis.delete(store.key("sw", "config"))
    monkeypatch.setattr(cli, "connect", lambda: store)
    assert cli.main(["list"]) == 0
    other, sw = capsys.readouterr().out.splitlines()
    assert other.split("\t")[1] == "other"
    assert "run agentihooks swarm sw remove again" in sw
    assert cli.main(["sw", "remove"]) == 0
    assert store.slugs() == ["other"]


@pytest.mark.feature("swarm-restore-lease")
def test_no_taker_of_the_tick_lock_works_on_a_half_restored_swarm(records: RedisStore, half: str) -> None:
    held = lease.acquire(records, "sw", commands.hive_id())
    assert held is not None
    assert controller.take_tick_lock(records, "sw", held, 60_000, "respawn") is None
    assert records.redis.get(records.key("sw", "tick-lock")) is None
    with pytest.raises(SwarmError, match="ended part way"):
        rename.rename_swarm(records, "sw", None, None, START)
    assert restore_parts.refusal(records, "sw") == half


@pytest.mark.feature("swarm-restore-lease")
def test_the_tick_watcher_tells_the_master_once_and_repairs_no_half_restored_swarm(
    records: RedisStore, half: str
) -> None:
    repair = Mock(return_value=[])
    stale = START + tick_heartbeat.LIMIT_MS
    told = [tick_watch.watch_pass(records, "sw", now, START, repair) for now in (stale, stale + 60_000)]
    assert told == [["told master@sw that a restore ended part way"], []]
    assert [item.text for item in InboxStore(records.redis).inbox("master@sw")].count(half) == 1
    records.redis.set(records.key("sw", restore_parts.RUNS), "another")
    assert tick_watch.watch_pass(records, "sw", stale + 86_400_000, START, repair) == []
    repair.assert_not_called()


@pytest.mark.feature("swarm-restore-lease")
def test_status_names_the_half_restored_swarm_before_it_has_a_config(
    records: RedisStore, saved: Saved, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    end_part_way(records, saved[0])
    monkeypatch.setattr(cli, "connect", lambda: records)
    cli.main(["sw", "status"])
    assert capsys.readouterr().out.splitlines()[-1] == restore_parts.refusal(records, "sw")
