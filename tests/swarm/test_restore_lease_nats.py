"""On NATS records: a restore that loses its lease, one beside a tick or over a large fencing document, and the way out
of one that ended part way."""

import json
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, current_thread, main_thread
from typing import Any

import pytest

from scripts.swarm import cli, commands, controller, fencing, lease, restore_parts
from scripts.swarm import store as store_module
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.inbox.test_a_change_before_the_commit_nats import meanwhile
from tests.swarm.test_restore_parts_nats import Saved, end_part_way, enlarge, exported
from tests.swarm.test_restore_parts_nats import records as records
from tests.swarm.test_restore_parts_nats import saved as saved
from tests.swarm.test_restore_parts_nats import url as url
from tests.swarm.test_snapshot import catalog as catalog
from tests.swarm.test_snapshot import env as env
from tests.swarm.test_snapshot import everything

LAST = "1299"
Env = tuple[RedisStore, Any, Any]


@pytest.fixture
def store(records: RedisStore) -> RedisStore:
    return records


@pytest.fixture
def small() -> Saved:
    """An exported swarm whose keys fit one step, and all its Redis held."""
    return exported(1)


def before_replace(patch: pytest.MonkeyPatch, change: Callable[[], object]) -> None:
    """Make change once the restore wrote the keys and is about to replace the fencing document."""
    replace = fencing.replace

    def late(*args: Any) -> None:
        change()
        replace(*args)

    patch.setattr(fencing, "replace", late)


def held_by(store: RedisStore) -> tuple[Any, ...]:
    """What a tick or a start would change; a refused tick still records its own timing."""
    claims = [store.claimant("sw", task) for task in ("t1", "t2")]
    return fencing.read(store, "sw"), store.agents("sw"), store.config("sw"), claims


def many_fences(store: RedisStore) -> None:
    fencing.migrate_records(store, "sw", writers_upgraded=True)
    fences = {str(number): 1 for number in range(1_100)}
    fencing.write(store, "sw", lambda doc: doc.update(epoch=4, fences=fences))


@pytest.mark.feature("swarm-restore-lease")
def test_a_restore_whose_lease_another_took_writes_nothing_more(
    records: RedisStore, saved: Saved, small: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_back, staged = store_module.write_back, list[str]()

    def other() -> None:
        records.redis.delete(records.key("sw", restore_parts.RUNS))
        records.restore("sw", small[0])

    def counted(pipe: Any, key: str, entry: dict[str, Any]) -> None:
        staged.append(key)
        if len(staged) == 600:
            meanwhile(records.redis, other)
        write_back(pipe, key, entry)

    monkeypatch.setattr(store_module, "write_back", counted)
    with pytest.raises(SwarmError, match="lost its lease and stopped"):
        records.restore("sw", saved[0])
    assert everything(records.redis) == small[1]
    assert restore_parts.refusal(records, "sw") == ""


@pytest.mark.feature("swarm-restore-lease")
@pytest.mark.parametrize("layout", ["records", "document"])
def test_a_restore_whose_lease_ended_leaves_the_fencing_and_its_mark(
    records: RedisStore, saved: Saved, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    if layout == "records":
        enlarge(records)
    else:
        fencing.write(records, "sw", lambda doc: doc["fences"].update(old=1))
    runs = records.key("sw", restore_parts.RUNS)
    before_replace(monkeypatch, lambda: meanwhile(records.redis, lambda: records.redis.delete(runs)))
    saved[0]["fencing"]["fences"] = {"new": 2}
    with pytest.raises(SwarmError, match="lost its lease and stopped"):
        records.restore("sw", saved[0], "/old.json")
    assert fencing.read(records, "sw")["fences"] == {"old": 1}
    assert "restore --from /old.json again" in restore_parts.refusal(records, "sw")
    assert records.slugs() == []


@pytest.mark.feature("swarm-restore-lease")
def test_a_restore_that_fits_one_step_is_refused_when_another_began_before_its_commit(
    records: RedisStore, saved: Saved, small: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun, go_on = Event(), Event()
    restoring: list[Future[None]] = []

    def blocked() -> None:
        if current_thread() is not main_thread():
            begun.set()
            assert go_on.wait(60)

    before_replace(monkeypatch, blocked)
    with ThreadPoolExecutor(1) as pool:

        def large() -> None:
            restoring.append(pool.submit(records.restore, "sw", saved[0]))
            assert begun.wait(60)

        meanwhile(records.redis, large)
        try:
            with pytest.raises(SwarmError, match="a restore or a removal of swarm sw is running"):
                records.restore("sw", small[0])
        finally:
            go_on.set()
        restoring[0].result(60)
    assert everything(records.redis) == saved[1]


@pytest.mark.feature("swarm-restore-lease")
def test_a_restore_that_fits_one_step_leaves_its_mark_until_the_fencing_is_back(
    records: RedisStore, small: Saved
) -> None:
    end_part_way(records, small[0])
    assert "restore --from /old.json again" in restore_parts.refusal(records, "sw")
    assert records.config("sw").state == "paused"
    records.restore("sw", small[0])
    assert everything(records.redis) == small[1]


@pytest.mark.feature("swarm-restore-lease")
def test_a_small_swarm_with_a_large_fencing_document_is_restored_whole(records: RedisStore, small: Saved) -> None:
    many_fences(records)
    small[0]["fencing"]["fences"] = {"new": 2}
    records.restore("sw", small[0])
    assert fencing.read(records, "sw")["fences"] == {"new": 2}
    assert restore_parts.refusal(records, "sw") == ""


@pytest.mark.feature("swarm-restore-lease")
def test_a_swarm_with_a_large_fencing_document_is_removed_and_keeps_its_epoch(records: RedisStore) -> None:
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    many_fences(records)
    records.remove("sw")
    found = fencing.read(records, "sw")
    assert (found["fences"], found["epoch"]) == ({}, 4)
    assert records.slugs() == []


@pytest.mark.feature("swarm-restore-lease")
def test_a_tick_the_wait_pass_and_a_start_leave_a_half_restored_swarm_alone(
    env: Env, saved: Saved, capsys: pytest.CaptureFixture[str]
) -> None:
    store, ledger, runtime = env
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    end_part_way(store, saved[0], "")
    before, why = held_by(store), restore_parts.refusal(store, "sw")
    assert cli.run_tick(store, "sw", ledger, runtime) == [why]
    assert cli.run_waits(store, "sw", ledger) == []
    assert cli.main(["sw", "start"]) == 1
    assert why in capsys.readouterr().err
    assert held_by(store) == before


@pytest.mark.feature("swarm-restore-lease")
def test_a_restore_waits_for_the_tick_that_began_before_it(
    records: RedisStore, saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    held = lease.acquire(records, "sw", commands.hive_id())
    assert held is not None
    token = controller.take_tick_lock(records, "sw", held, 60_000)
    assert token is not None
    monkeypatch.setattr(restore_parts, "PASS_WAIT_S", 0.0)
    with pytest.raises(SwarmError, match="a tick of swarm sw is still running"):
        records.restore("sw", saved[0])
    assert restore_parts.refusal(records, "sw") == ""
    monkeypatch.setattr(restore_parts, "PASS_WAIT_S", 60.0)
    asked, ticking = Event(), controller.ticking

    def seen(*args: Any) -> bool:
        found = ticking(*args)
        asked.set()
        return found

    monkeypatch.setattr(controller, "ticking", seen)
    with ThreadPoolExecutor(1) as pool:
        restoring = pool.submit(records.restore, "sw", saved[0])
        assert asked.wait(30)
        time.sleep(0.2)
        assert not restoring.done()
        assert records.redis.get(records.key("sw", "filler", LAST)) is None
        controller.release_tick_lock(records, "sw", token)
        restoring.result(60)
    assert records.redis.get(records.key("sw", "filler", LAST)) == LAST


@pytest.mark.feature("swarm-restore-lease")
def test_a_tick_that_takes_its_lock_during_a_restore_lets_it_go(
    env: Env, saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, runtime = env
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    written, go_on, take = Event(), Event(), controller.take_tick_lock
    restoring: list[Future[None]] = []

    def blocked() -> None:
        written.set()
        assert go_on.wait(60)

    before_replace(monkeypatch, blocked)
    with ThreadPoolExecutor(1) as pool:

        def late(*args: Any) -> str | None:
            restoring.append(pool.submit(store.restore, "sw", saved[0]))
            assert written.wait(60)
            return take(*args)

        monkeypatch.setattr(controller, "take_tick_lock", late)
        try:
            refused = cli.run_tick(store, "sw", ledger, runtime)
            assert refused == ["a restore or a removal of swarm sw is running; wait until it ends"]
            assert store.redis.get(store.key("sw", "tick-lock")) is None
        finally:
            go_on.set()
        restoring[0].result(60)
    assert {agent.name for agent in store.agents("sw")} == set(saved[0]["keys"][store.key("sw", "agents")]["value"])


@pytest.mark.feature("swarm-restore-lease")
def test_remove_clears_a_half_restored_swarm_whose_agents_are_gone(
    env: Env, saved: Saved, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, runtime = env
    end_part_way(store, saved[0])
    name = store.agents("sw")[0].name
    runtime.live.add(name)
    assert cli.main(["sw", "remove"]) == 1
    assert f"still has live agents ({name})" in capsys.readouterr().err
    assert restore_parts.refusal(store, "sw")
    runtime.live.clear()
    assert cli.main(["sw", "remove"]) == 0
    assert "seat memory" in json.loads(capsys.readouterr().out)["kept"]
    assert list(store.redis.scan_iter(match=store.key("sw", "*"))) == []
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    assert (store.slugs(), store.agents("sw")) == (["sw"], [])
