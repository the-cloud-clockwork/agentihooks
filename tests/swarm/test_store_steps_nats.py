"""The swarm store retires a row and dumps keys the same in memory, by its doubles, and on NATS records, by its steps."""

import random
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Lock
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import store as store_module
from scripts.swarm.store_steps import retire_row
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened, shares
from tests.swarm.test_snapshot import catalog as catalog
from tests.swarm.test_snapshot import seed

PARTS = ("agents", "hosts", "since")
KEYS = ("text", "hash", "list", "set", "zset", "stream", "missing")
FILES = (*shares("tests/swarm/test_execution_retirement.py", 3), *shares("tests/swarm/test_snapshot.py", 4))
REPLACES_THE_SCRIPT = """
test_execution_retirement.py::test_drop_refuses_persistent_contention_without_partial_changes
test_execution_retirement.py::test_a_drop_with_a_before_write_never_commits_through_the_row_fallback
"""
EXTENDS_THE_FAKE = """
test_snapshot.py::test_export_reads_no_key_of_another_swarm
test_snapshot.py::test_a_delivery_closing_during_export_never_pairs_an_old_item_with_a_newer_journal
test_snapshot.py::test_a_delivery_closing_during_export_never_leaves_its_address_waiting_without_pending_mail
test_snapshot.py::test_an_export_over_more_keys_than_one_batch_reads_them_in_bounded_scripts_that_keep_each_address_whole
test_snapshot.py::test_dump_packs_groups_in_order_and_runs_a_group_larger_than_a_batch_alone
"""
LEFT_OUT = [f"tests/swarm/{name}" for name in (REPLACES_THE_SCRIPT + EXTENDS_THE_FAKE).split()]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("store") / "nats") as found:
        yield found


@pytest.fixture
def clients(url: str, request: pytest.FixtureRequest) -> Iterator[tuple[Any, Any]]:
    from tests.store_double import StoreDouble

    with opened(url, f"store-{abs(hash(request.node.name))}") as records:
        yield StoreDouble(), records


@pytest.mark.feature("swarm-store-steps-on-records")
def test_random_retirements_answer_and_store_the_same(clients: tuple[Any, Any]) -> None:
    pick, answers = random.Random(3), set[bool]()
    for number in range(50):
        name, held = pick.choice("abc"), pick.choice(("one", "two"))
        previous, row = pick.choice((held, held, "", "other")), pick.choice(("", f"row {number}"))
        fill = pick.random() < 0.7
        for client in clients:
            if fill:
                for part in PARTS:
                    client.hset(part, name, held)
        on_memory, on_records = (retire_row(each, PARTS, "history", name, previous, row, 4) for each in clients)
        assert on_records == on_memory
        answers.add(on_memory)
        memory, records = ([*map(each.hgetall, PARTS), each.lrange("history", 0, -1)] for each in clients)
        assert records == memory
        assert len(memory[-1]) <= 4
    assert answers == {True, False}


@pytest.mark.feature("swarm-store-steps-on-records")
def test_a_dump_reads_every_kind_of_key_the_same(clients: tuple[Any, Any]) -> None:
    for client in clients:
        client.set("text", "ü", px=60_000)
        client.hset("hash", mapping={str(n): "v" * n for n in range(700)})
        client.rpush("list", "b", "a", "b")
        client.sadd("set", "x", "y", "z")
        client.zadd("zset", {"m": 1.5, "n": 2})
        client.xadd("stream", {"f": "v"})
    asked: dict[str, list[str]] = {"set": ["x", "absent", "z"], "nothing": ["x"], "unasked": []}
    names: list[str] = [*KEYS]
    groups = [(names, asked)]
    (memory, held), (records, held_there) = (store_module._dump(client, groups) for client in clients)
    ends = [{key: row.pop("ttl_ms") for key, row in dumped.items()} for dumped in (memory, records)]
    assert list(memory) == list(KEYS[:5])
    assert [key for key in KEYS if records.get(key) != memory.get(key)] == []
    assert memory["zset"]["value"] == [("m", 1.5), ("n", 2.0)]
    assert held_there == held == {"set": ["x", "z"]}
    assert all(0 < found.pop("text") <= 60_000 for found in ends)
    assert ends[0] == ends[1] == dict.fromkeys(KEYS[1:5], 0)


def before_commit(client: Any, key: str, change: Callable[[], object]) -> list[int]:
    """Make change once, when a step that read key is about to commit. The answer gets how many records each step read."""
    from scripts.inbox.record_layout import head_of

    records, reads, pending = client.store.records, list[int](), [change]
    commit, lock = records.commit, Lock()

    def late(step: Any) -> None:
        with lock:
            reads.append(len(step.read))
            now = pending.pop() if pending and head_of(key) in step.read else None
        if now is not None:
            now()
        commit(step)

    records.commit = late
    return reads


@pytest.mark.feature("swarm-store-steps-on-records")
def test_a_row_that_changes_before_the_commit_is_not_retired(clients: tuple[Any, Any]) -> None:
    _, records = clients
    for part in PARTS:
        records.hset(part, "a", "one")
    before_commit(records, "agents", lambda: records.hset("agents", "a", "two"))
    assert not retire_row(records, PARTS, "history", "a", "one", "row", 4)
    assert [records.hgetall(part) for part in PARTS] == [{"a": "two"}, {"a": "one"}, {"a": "one"}]
    assert records.lrange("history", 0, -1) == []


@pytest.mark.feature("swarm-store-steps-on-records")
def test_an_agent_that_retires_during_a_dump_is_in_the_registry_or_in_the_history(
    clients: tuple[Any, Any], catalog: None
) -> None:
    _, records = clients
    store = store_module.RedisStore(records)
    seed(store, "sw")
    eng = next(agent.name for agent in store.agents("sw") if agent.lane == "eng")
    before_commit(records, store.key("sw", "agents"), lambda: store.drop_agent("sw", eng))
    exported = store.export("sw")["keys"]
    assert eng not in store.redis.hgetall(store.key("sw", "agents"))
    assert eng not in exported[store.key("sw", "agents")]["value"]
    assert any(eng in row for row in exported[store.key("sw", "history")]["value"])


@pytest.mark.feature("swarm-store-steps-on-records")
def test_a_delivery_that_closes_during_a_dump_is_exported_whole(clients: tuple[Any, Any], catalog: None) -> None:
    _, records = clients
    store, inbox = store_module.RedisStore(records), InboxStore(records)
    seed(store, "sw")
    eng = next(agent.name for agent in store.agents("sw") if agent.lane == "eng")
    item = inbox.send("operator", eng, "close me while the snapshot reads")
    for number in range(50):
        records.set(store.key("sw", "filler", str(number)), "1")
    held, history = inbox.key("item", item.id), inbox.key("history", item.id)
    reads = before_commit(records, held, lambda: inbox.close(item.id, eng, "done", "answered meanwhile"))
    state = store.export("sw")
    assert state["keys"][held]["value"]["state"] == "done"
    assert state["keys"][held]["value"] == records.hgetall(held)
    assert state["keys"][history]["value"] == records.lrange(history, 0, -1)
    for shared in ("waiting", "indexed", "open-indexed"):
        assert (eng in state["members"].get(inbox.key(shared), [])) == records.sismember(inbox.key(shared), eng)
    assert max(reads) < 50


@pytest.mark.feature("swarm-store-steps-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_store_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", LEFT_OUT)
