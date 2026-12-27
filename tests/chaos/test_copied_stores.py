from types import SimpleNamespace
from typing import cast

import pytest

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
