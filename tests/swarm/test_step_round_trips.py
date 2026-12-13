import argparse
import json
import os
from contextvars import copy_context
from threading import Thread
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import store as swarm_store
from scripts.swarm import tick_report, timing
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit


def pooled(url: str) -> Any:
    """Return a fakeredis client from the store's pooled client for ``url``, its connection already open."""
    import fakeredis

    server = fakeredis.FakeServer()
    client = swarm_store._pooled_client(
        lambda url, **options: fakeredis.FakeRedis(server=server, decode_responses=True), url, os.getpid()
    )
    client.ping()
    return client


def finished(err: str, name: str) -> dict[str, Any]:
    """Return the last finished record of step ``name`` among the step events in ``err``."""
    rows = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    return [row for row in rows if row.get("step") == name and row.get("phase") == "finished"][-1]


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_step_counts_each_command_and_each_pipeline_that_reaches_redis_as_one_round_trip(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = pooled("redis://trips/commands")
    client.set("before", "1")
    with timing.tick("sw"):
        client.get("between")
        with timing.step("probe"):
            client.set("a", "1")
            client.get("a")
            pipe = client.pipeline(transaction=False)
            pipe.get("a")
            pipe.get("b")
            pipe.execute()
            client.pipeline().execute()
    client.get("after")
    assert finished(capsys.readouterr().err, "probe")["redis_trips"] == 3


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_connection_opened_inside_a_step_counts_its_handshake_for_that_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import fakeredis

    server = fakeredis.FakeServer()
    client = swarm_store._pooled_client(
        lambda url, **options: fakeredis.FakeRedis(server=server, db=1, decode_responses=True),
        "redis://trips/handshake",
        os.getpid(),
    )
    with timing.tick("sw"):
        with timing.step("opens"):
            client.get("a")
        with timing.step("reuses"):
            client.get("a")
    err = capsys.readouterr().err
    assert finished(err, "opens")["redis_trips"] >= 2
    assert finished(err, "reuses")["redis_trips"] == 1


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_send_that_raises_before_reaching_redis_counts_no_round_trip(capsys: pytest.CaptureFixture[str]) -> None:
    import fakeredis
    import redis

    server = fakeredis.FakeServer()
    client = swarm_store._pooled_client(
        lambda url, **options: fakeredis.FakeRedis(server=server, decode_responses=True),
        "redis://trips/failed",
        os.getpid(),
    )
    connection = client.connection_pool.get_connection()
    server.connected = False
    with timing.tick("sw"), timing.step("fails"), pytest.raises(redis.ConnectionError):
        connection.send_command("GET", "a")
    assert finished(capsys.readouterr().err, "fails")["redis_trips"] == 0


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_watched_pipeline_counts_each_command_it_sends_at_once_and_its_unwatch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = pooled("redis://trips/watch")
    with timing.tick("sw"), timing.step("watch"):
        with client.pipeline() as pipe:
            pipe.watch("a")
            pipe.get("a")
            pipe.multi()
            pipe.set("a", "2")
            pipe.execute()
        with client.pipeline() as pipe:
            pipe.watch("b")
            pipe.get("b")
    assert finished(capsys.readouterr().err, "watch")["redis_trips"] == 6


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_thread_carrying_the_step_context_counts_for_it_and_a_plain_thread_for_no_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = pooled("redis://trips/threads")
    with timing.tick("sw"), timing.step("fan"):
        carried = Thread(target=copy_context().run, args=(client.get, "a"))
        carried.start()
        carried.join()
        plain = Thread(target=client.get, args=("a",))
        plain.start()
        plain.join()
    assert finished(capsys.readouterr().err, "fan")["redis_trips"] == 1


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_step_run_on_a_lane_worker_thread_counts_its_own_trips_apart_from_the_scheduling_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = pooled("redis://trips/lane")

    def twice() -> None:
        client.get("a")
        client.get("b")

    with timing.tick("sw"):
        worker = Thread(
            target=copy_context().run, args=(timing.within, 5.0, twice), kwargs={"lane": "slow", "name": "lane"}
        )
        with timing.step("scheduling"):
            worker.start()
            client.get("a")
            worker.join()
    err = capsys.readouterr().err
    assert (finished(err, "lane")["redis_trips"], finished(err, "scheduling")["redis_trips"]) == (2, 1)


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_a_nested_step_counts_for_itself_and_for_the_step_around_it(capsys: pytest.CaptureFixture[str]) -> None:
    client = pooled("redis://trips/nested")
    with timing.tick("sw"), timing.step("outer"):
        client.get("a")
        with timing.step("inner"):
            client.get("a")
            client.get("b")
    err = capsys.readouterr().err
    assert (finished(err, "inner")["redis_trips"], finished(err, "outer")["redis_trips"]) == (2, 3)


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_the_appended_step_record_carries_its_count_and_its_own_append_counts_for_the_step_around_it() -> None:
    client = pooled("redis://trips/appended")
    store = RedisStore(client)
    with timing.tick("sw", store), timing.step("outer"):
        with timing.step("inner"):
            client.get("a")
    rows = [json.loads(fields["record"]) for _, fields in client.xrange(store.key("sw", "tick:steps"))]
    assert [(row["step"], row["redis_trips"]) for row in rows] == [("inner", 1), ("outer", 2)]


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_the_pooled_client_counts_a_redis_client_in_place_and_leaves_a_double_as_it_is() -> None:
    import fakeredis

    real = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    double = SimpleNamespace(ping=Mock())
    assert swarm_store._pooled_client(lambda url, **options: real, "redis://trips/real", os.getpid()) is real
    assert swarm_store._pooled_client(lambda url, **options: double, "redis://trips/double", os.getpid()) is double
    assert set(vars(double)) == {"ping"}


@pytest.mark.feature("swarm-tick-step-round-trips")
def test_the_tick_report_prints_the_median_and_most_round_trips_of_each_counted_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    passed = {"pass_id": "a", "start_ms": 1000, "end_ms": 2000, "wall_s": 1.0}
    store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps(passed)})
    rows = [("reap", 3), ("reap", 5), ("reap", 4), ("verify", 2), ("verify", 4), ("exits sweep", None)]
    for name, trips in rows:
        row = {"pass_id": "a", "step": name, "wall_s": 1.0, "own_cpu_s": 0.5, "reaped_child_cpu_s": 0.0}
        if trips is not None:
            row["redis_trips"] = trips
        store.redis.xadd(store.key("sw", "tick:steps"), {"record": json.dumps(row)})
    assert tick_report.read(store, "sw", 1)["round_trips"] == [
        {"step": "reap", "upper_median": 4, "most": 5},
        {"step": "verify", "upper_median": 4, "most": 4},
    ]
    tick_report.command(store, argparse.Namespace(slug="sw", passes=1))
    out = capsys.readouterr().out
    assert "Step  Round trips upper median  Round trips most\nreap  4  5\nverify  4  4\nCPU share" in out
