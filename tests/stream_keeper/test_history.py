import asyncio
from dataclasses import replace
from pathlib import Path
from typing import cast

import nats
import pytest
from nats.aio.client import Client

from scripts.events.nats import KV_HISTORY
from scripts.stream_keeper import alone, mend, service, watch
from scripts.stream_keeper.service import Keeper
from tests.events.nats_server import running
from tests.stream_keeper.test_kept_streams import lines, stream, view
from tests.stream_keeper.test_service import GATE_WAS, Answers, journal, looks, settings
from tests.stream_keeper.test_watch import A, C, held

SWARM = {"name": "KV_swarm-records", "subjects": ["$KV.swarm-records.>"], "max_msgs_per_subject": KV_HISTORY}
ONE, TWO = "$KV.swarm-records.one", "$KV.swarm-records.two"


def with_history(name: str, wanted: int = 3, leader: str = "") -> watch.Stream:
    return replace(stream(name, wanted, leader), history=True)


@pytest.mark.feature("keeper-refuses-a-stream-that-keeps-a-history")
def test_a_stream_keeps_a_history_unless_its_own_settings_keep_one_record_a_subject() -> None:
    def read(settings: dict[str, object]) -> watch.Stream:
        said = held("", 14) | {"config": {"num_replicas": 3, **settings}}
        return watch.joined({A: (C, {("$G", "AGENTIHOOKS_EVENTS"): said}, {})}).streams["AGENTIHOOKS_EVENTS"]

    assert read({"max_msgs_per_subject": 1}).history is False
    assert [read({"max_msgs_per_subject": most}).history for most in (-1, 0, 5)] == [True, True, True]
    assert read({}).history is True
    assert watch.Stream("KV_kept", "$G", 3, ()).history is False


@pytest.mark.feature("keeper-refuses-a-stream-that-keeps-a-history")
def test_a_keeper_that_acts_refuses_a_stream_that_keeps_a_history_once_and_opens_the_gate_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = Keeper(settings(tmp_path)), list[str]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        repaired.append(stream.name)
        return service.Outcome(stream.name, "20261227T030000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(Keeper, "prune", lambda self, name: None)
    cut = view(stream("KV_hub-leases"), with_history("AGENTIHOOKS_EVENTS"))
    mended = view(stream("KV_hub-leases", leader="nats-1"), with_history("AGENTIHOOKS_EVENTS"))
    looks(monkeypatch, cut, cut, mended, mended)

    for now in (0.0, 3.0, 8.0, 13.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert repaired == ["KV_hub-leases"]
    assert journal(tmp_path) == [("AGENTIHOOKS_EVENTS", "refused"), ("KV_swarm-records", "opened")]
    refused = lines(tmp_path)[0]
    assert (refused["why"], refused["alert"]) == (service.HISTORY, True)
    assert "more than one record a subject" in service.HISTORY


@pytest.mark.feature("keeper-refuses-a-stream-that-keeps-a-history")
def test_a_keeper_that_only_looks_says_once_that_it_would_refuse_such_a_stream_and_names_it_at_its_first_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    alone = replace(stream("EVENTS_OF_ONE", wanted=1), history=True)
    seen = view(
        stream("KV_hub-leases"), with_history("AGENTIHOOKS_EVENTS"), with_history("CHAT", leader="nats-1"), alone
    )
    looks(monkeypatch, seen, seen, seen)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert told[0] == {
        "step": "first look",
        "leaders": {"AGENTIHOOKS_EVENTS": "", "CHAT": "nats-1", "KV_hub-leases": ""},
        "silent": [],
        "history": ["AGENTIHOOKS_EVENTS", "CHAT"],
    }
    assert journal(tmp_path) == [("AGENTIHOOKS_EVENTS", "would refuse"), ("KV_hub-leases", "would repair")]
    would = lines(tmp_path)[0]
    assert (would["why"], would["alert"]) == (service.HISTORY, True)


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_keeper_with_mends_history_acts_on_a_stream_that_keeps_a_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = Keeper(replace(settings(tmp_path), mends_history=True)), list[str]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        repaired.append(stream.name)
        return service.Outcome(stream.name, "20261227T030000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(Keeper, "prune", lambda self, name: None)
    cut = view(stream("KV_hub-leases"), with_history("AGENTIHOOKS_EVENTS"))
    looks(monkeypatch, cut, cut)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert sorted(repaired) == ["AGENTIHOOKS_EVENTS", "KV_hub-leases"]
    assert journal(tmp_path) == [("KV_swarm-records", "opened")]


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_keeper_that_only_looks_with_mends_history_says_it_would_repair_a_stream_with_a_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True, mends_history=True), told.append)
    seen = view(stream("KV_hub-leases"), with_history("AGENTIHOOKS_EVENTS"))
    looks(monkeypatch, seen, seen, seen)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert journal(tmp_path) == [("AGENTIHOOKS_EVENTS", "would repair"), ("KV_hub-leases", "would repair")]


async def holding(url: str, *records: tuple[str, bytes]) -> Client:
    """A connection to a server whose gate stream keeps a history and holds the records."""
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(config=None, **SWARM)
    for subject, body in records:
        await js.publish(subject, body)
    return client


async def bodies(client: Client, name: str, subject: str) -> list[bytes]:
    """The records the stream holds of the subject, oldest first."""
    held = [sequence for sequence, found in await alone.rows(client, name) if found == subject]
    return [(await mend.at(client, name, sequence)).data for sequence in held]


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_keeper_gives_a_stream_made_anew_every_record_of_the_newest_copy_but_never_its_gate(
    tmp_path: Path,
) -> None:
    keeper = Keeper(replace(settings(tmp_path), mends_history=True))
    gate, name = keeper.settings.gate_subject, keeper.settings.gate_stream

    async def scene(copy_url: str, live_url: str) -> None:
        copy = await holding(copy_url, (gate, b"records since the start"), (ONE, b"v1"), (ONE, b"v2"))
        live = await holding(live_url, (gate, service.HELD))
        try:
            done = await keeper.written_back_history(live, copy, name, mend.Floor(0, 1), False)

            assert (done.owed, done.written, done.raced, done.short) == (2, 2, set(), {})
            assert await bodies(live, name, ONE) == [b"v1", b"v2"]
            assert await bodies(live, name, gate) == [service.HELD]
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))

    assert not (tmp_path / "rescue" / "journal.jsonl").exists()


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_keeper_gives_a_kept_stream_what_the_newest_copy_holds_above_it_and_stops_when_it_does_not_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), mends_history=True))
    name = keeper.settings.gate_stream

    async def lost(client: Client, stream: str, done: list[tuple[str, int, str, bool]]) -> list[str]:
        return [f"{subject}@{sequence}" for subject, sequence, _, _ in done]

    async def scene(copy_url: str, live_url: str) -> None:
        early = [(ONE, b"v1"), (TWO, b"w1")]
        copy = await holding(copy_url, *early, (ONE, b"v2"), (TWO, b"w2"), (ONE, b"v3"))
        live = await holding(live_url, *early, (TWO, b"raced"))
        try:
            monkeypatch.setattr(mend, "missing_history", lost)
            with pytest.raises(service.CannotFinish, match="1 records written back do not read back") as stopped:
                await keeper.written_back_history(live, copy, name, mend.Floor(2), True)
            assert f"{ONE}@4" in str(stopped.value)
            assert await bodies(live, name, ONE) == [b"v1", b"v2"]
            monkeypatch.undo()

            done = await keeper.written_back_history(live, copy, name, mend.Floor(2), True)

            assert (done.owed, done.written, done.raced, done.short) == (0, 0, {ONE, TWO}, {})
            assert await bodies(live, name, TWO) == [b"w1", b"raced"]
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_record_the_leading_copy_lost_below_a_newer_one_of_its_subject_is_told_with_an_alert_and_not_written(
    tmp_path: Path,
) -> None:
    keeper = Keeper(replace(settings(tmp_path), mends_history=True))
    name = keeper.settings.gate_stream

    async def scene(copy_url: str, live_url: str) -> None:
        both = [(ONE, b"v1"), (ONE, b"v2"), (TWO, b"w1"), (ONE, b"v3")]
        copy = await holding(copy_url, *both, (TWO, b"w2"))
        live = await holding(live_url, *both)
        try:
            await live.jetstream().delete_msg(name, 2)

            done = await keeper.written_back_history(live, copy, name, mend.Floor(4), True)

            assert (done.owed, done.written, done.raced, done.short) == (1, 1, set(), {ONE: 1})
            assert await bodies(live, name, ONE) == [b"v1", b"v3"]
            assert await bodies(live, name, TWO) == [b"w1", b"w2"]
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))

    assert journal(tmp_path) == [(name, "short of the newest copy")]
    told = lines(tmp_path)[0]
    assert (told["records"], told["subjects"], told["first"], told["alert"]) == (1, 1, [ONE], True)
