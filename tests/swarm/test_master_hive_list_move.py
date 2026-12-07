"""Master hive list: master move fail over and accept never send a master to an unlisted hive."""

import pytest

from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError
from tests.swarm.test_tick import store  # noqa: F401

NOW = 10_000_000
GRACE_MS = 300_000


def hive(swarm: RedisStore, name: str, beat: int) -> None:
    from scripts.hive import registry

    registry.update(swarm.redis, name, ["ui=yes"])
    slots = [{"harness": "claude", "account": "one", "kind": "subscription"}]
    registry.beat(swarm.redis, name, {"heartbeat_at": beat, "slots": slots, "repos": ["/repo"]})


def live_master(swarm: RedisStore, on: str) -> AgentRecord:
    name = swarm.next_name("sw", MASTER)
    record = AgentRecord(
        name, MASTER, MASTER, harness="claude", account="one", seat="master@sw", hive=on, runtime_target={"host_id": on}
    )
    master = swarm.start_execution("sw", record)
    swarm.seats.occupy("master@sw", name, 1)
    return master


class NoLivePanes:
    def live_names(self) -> set[str]:
        return set()


@pytest.mark.feature("master-hive-list-move")
def test_a_master_move_order_to_an_unlisted_hive_is_refused(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "root", NOW)
    hive(store, "vm", NOW)
    live_master(store, "root")
    store.update("sw", master_hives=["root", "spare"])
    with pytest.raises(SwarmError, match="^hive vm is not in the master hive list: root, spare$"):
        master_move.order(store, "sw", "vm", NOW)
    assert master_move.pending(store, "sw") is None


@pytest.mark.feature("master-hive-list-move")
def test_a_master_move_order_to_a_later_listed_hive_still_follows_the_list(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "root", NOW)
    hive(store, "vm", NOW)
    live_master(store, "spare")
    store.update("sw", master_hives=["root", "vm"])
    with pytest.raises(SwarmError, match="the master cannot move to hive vm"):
        master_move.order(store, "sw", "vm", NOW)
    assert master_move.order(store, "sw", "root", NOW)["to"] == "root"


@pytest.mark.feature("master-hive-list-move")
def test_fail_over_never_moves_the_master_to_an_unlisted_live_hive(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "root", NOW - GRACE_MS - 1)
    hive(store, "vm", NOW)
    master = live_master(store, "root")
    store.update("sw", master_hives=["root"])
    actions = master_move.fail_over("sw", store.config("sw"), store, NoLivePanes(), NOW)
    assert actions == [f"moved master {master.name} off lost hive root"]
    assert (master_move.pending(store, "sw") or {})["to"] == ""
    assert store.redis.hget(master_move.fenced("root"), master.execution_id)


@pytest.mark.feature("master-hive-list-move")
def test_master_move_target_takes_the_first_live_listed_hive(store: RedisStore) -> None:  # noqa: F811
    from scripts.hive import placement
    from scripts.swarm import master_move

    hive(store, "root", NOW)
    hive(store, "vm", NOW)
    master = live_master(store, "lost")
    store.update("sw", master_hives=["spare", "vm", "root"])
    assert master_move.target(store, store.config("sw"), master, NOW) == "vm"
    store.update("sw", master_hives=["spare"])
    assert master_move.target(store, store.config("sw"), master, NOW) == placement.Wait(
        "no listed master hive is live: spare"
    )


@pytest.mark.feature("master-hive-list-move")
def test_an_empty_list_keeps_fail_over_to_any_live_hive(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "root", NOW - GRACE_MS - 1)
    hive(store, "vm", NOW)
    live_master(store, "root")
    master_move.fail_over("sw", store.config("sw"), store, NoLivePanes(), NOW)
    assert (master_move.pending(store, "sw") or {})["to"] == "vm"
