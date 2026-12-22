"""The swarm store retires a row and dumps keys the same on Redis, by its scripts, and on NATS records, by its steps."""

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm.store_steps import dump_keys, retire_row
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

PARTS = ("agents", "hosts", "since")
KEYS = ("text", "hash", "list", "set", "zset", "stream", "missing")
FILES = ("tests/swarm/test_execution_retirement.py", "tests/swarm/test_snapshot.py")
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
    import fakeredis

    with opened(url, f"store-{abs(hash(request.node.name))}") as records:
        yield fakeredis.FakeRedis(decode_responses=True), records


def normal(answer: list[Any]) -> list[Any]:
    """The answer with a set's members in order, a score as a number and a time to live as whether there is one."""
    rows, found = answer
    shown: list[Any] = []
    for kind, value, left in rows:
        if kind == "set":
            value = sorted(value)
        if kind == "zset":
            value = [float(word) if place % 2 else word for place, word in enumerate(value)]
        shown.append((kind, value, left > 0 or left))
    return [shown, found]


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
        on_redis, on_records = (retire_row(each, PARTS, "history", name, previous, row, 4) for each in clients)
        assert on_records == on_redis
        answers.add(on_redis)
        redis, records = ([*map(each.hgetall, PARTS), each.lrange("history", 0, -1)] for each in clients)
        assert records == redis
        assert len(redis[-1]) <= 4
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
    checks = [("set", ["x", "absent", "z"]), ("nothing", ["x"])]
    redis, records = (normal(dump_keys(client, KEYS, checks)) for client in clients)
    assert records == redis
    assert [kind for kind, _, _ in redis[0]] == ["string", "hash", "list", "set", "zset", "stream", "none"]
    assert redis[1] == [["x", "z"], []]


@pytest.mark.feature("swarm-store-steps-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_store_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", LEFT_OUT)
