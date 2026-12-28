from types import SimpleNamespace
from typing import cast

import pytest

from scripts.events.nats import KV_HISTORY
from scripts.stream_keeper import watch
from tests.chaos import gate, power
from tests.chaos.test_whole_gate import with_starters

pytestmark = pytest.mark.unit


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_the_play_holds_a_store_beside_the_record_stores_that_is_copied_and_kept_as_they_are() -> None:
    assert power.STORES == (*power.BUCKETS, power.BESIDE) and power.BESIDE not in power.BUCKETS
    assert power.COPIED == tuple(("$G", power.stream(store)) for store in power.STORES)


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_stream_with_more_than_one_copy_and_no_leader_after_the_way_back_is_a_miss_by_its_name() -> None:
    assert gate.misses(with_starters() | {"leaderless": []}) == []
    assert gate.misses(with_starters() | {"leaderless": ["KV_hub-leases", "KV_hives"]}) == [
        "KV_hub-leases holds more than one copy and has no leader after the way back",
        "KV_hives holds more than one copy and has no leader after the way back",
    ]


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_a_play_whose_keeper_left_no_record_that_ends_with_the_gate_opened_is_a_miss() -> None:
    opened, led = ({"stream": gate.GATE_STREAM, "step": step} for step in ("opened", "led"))
    said = "the keeper left no record beside the gate that ends with the gate opened"

    assert gate.misses(with_starters() | {"record": [led, opened]}) == []
    assert gate.misses(with_starters() | {"record": []}) == [said]
    assert gate.misses(with_starters() | {"record": [opened, led]}) == [said]


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_stream_with_a_history_that_came_back_by_the_keeper_holds_more_than_one_record_of_a_subject() -> None:
    beside = power.stream(power.BESIDE)
    report = with_starters()
    steps = ("seen", "secured", "read", "begun", "led", "mended")
    lines = report["keeper"]
    report["keeper"] = [*lines[:-1], *({"stream": beside, "step": step} for step in steps), lines[-1]]
    history = {"copy_messages": 100, "copy_subjects": 20, "live_messages": 100, "live_subjects": 20}
    report["streams"][beside] = {
        "leader": power.SERVERS[1],
        "way": "by the keeper, made anew",
        "led_after_s": 20.0,
        "after_s": 30.0,
        "takes": True,
        "lost": [],
        "unheld": [],
        "revived": [],
        "history": {**history, "newest_copy": "nats-1"},
    }

    assert gate.misses(report) == []

    thin = {**history, "live_messages": 20, "live_subjects": 20, "newest_copy": "nats-1"}
    report["streams"][beside]["history"] = thin

    assert gate.misses(report) == [
        f"{beside} holds no subject with more than one record though its newest copy did",
        f"{beside} holds 20 records of 20 subjects, its newest copy held 100 of 20",
    ]

    report["streams"][beside]["history"] = {**history, "live_messages": 99, "newest_copy": "nats-1"}

    assert gate.misses(report) == [f"{beside} holds 99 records of 20 subjects, its newest copy held 100 of 20"]

    report["streams"][beside]["history"] = {**history, "live_subjects": 19, "newest_copy": "nats-1"}

    assert gate.misses(report) == [f"{beside} holds 100 records of 19 subjects, its newest copy held 100 of 20"]

    report["streams"][beside]["history"] = {"live_messages": 5, "live_subjects": 5}

    assert gate.misses(report) == []


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_newest_copy_a_stream_came_back_from_is_read_from_the_keepers_journal() -> None:
    lines = [
        {"stream": "KV_beside-the-records", "step": "read", "copies": {"a": {"messages": 9, "subjects": 3}}},
        {"stream": "KV_beside-the-records", "step": "mended", "notes": ["newest copy a"]},
        {"stream": "KV_swarm-records", "step": "opened"},
    ]

    assert power.history_counts("KV_beside-the-records", lines) == {
        "newest_copy": "a",
        "copy_messages": 9,
        "copy_subjects": 3,
    }
    assert power.history_counts("KV_swarm-records", lines) == {}


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_store_beside_the_records_is_made_and_emptied_of_a_key_as_the_swarm_does_with_its_own_stores() -> None:
    assert power.made(power.BESIDE, 3) == {
        "name": "KV_beside-the-records",
        "subjects": ["$KV.beside-the-records.>"],
        "max_msgs_per_subject": KV_HISTORY,
        "discard": "new",
        "deny_delete": True,
        "storage": "file",
        "num_replicas": 3,
    }
    records = power.made(power.BUCKETS[0], 2)
    assert (records["max_msgs_per_subject"], records["allow_msg_ttl"], records["num_replicas"]) == (1, True, 2)
    assert power.erased(power.BESIDE) == {"KV-Operation": "DEL"}
    assert power.erased(power.BUCKETS[0]) == {"KV-Operation": "DEL", "Nats-TTL": "1s"}


def test_the_play_names_every_stream_with_more_than_one_copy_that_no_server_leads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = list[dict[str, str]]()
    streams = {
        "KV_led": watch.Stream("KV_led", "$G", 3, (), "nats-1"),
        "KV_single": watch.Stream("KV_single", "$G", 1, ()),
        "KV_two": watch.Stream("KV_two", "$G", 2, ()),
        "EVENTS": watch.Stream("EVENTS", "$G", 3, ()),
    }

    def read(monitors: dict[str, str]) -> watch.View:
        asked.append(monitors)
        return watch.View(streams, "nats-1")

    monkeypatch.setattr(watch, "read", read)
    servers = [SimpleNamespace(name=f"nats-{number}", monitor=8220 + number) for number in range(2)]

    assert power.leaderless(cast(power.Cluster, SimpleNamespace(servers=servers))) == ["EVENTS", "KV_two"]
    assert asked == [{"nats-0": "http://127.0.0.1:8220", "nats-1": "http://127.0.0.1:8221"}]
