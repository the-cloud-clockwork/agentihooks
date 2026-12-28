import asyncio
import json
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from nats.aio.client import Client
from nats.errors import TimeoutError as NoAnswer

from scripts.events.record_names import BUCKET
from scripts.hub import outages
from scripts.inbox.records import GATE
from scripts.stream_keeper import mend, service, watch
from scripts.stream_keeper.service import Keeper, Outcome
from tests.stream_keeper.test_service import GATE_WAS, Answers, down, journal, looks, settings

RECORD = "$KV.swarm-records._keeper"
OPENED = ("KV_swarm-records", "opened")
LED = watch.View({}, "nats-0", ())


async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> Outcome:
    """The lines a repair leaves in the journal, with nothing asked of a server."""
    done = Outcome(stream.name, "20261227T030000Z", "nats-1", ("nats-0", "nats-2"), True, floor=14, written=3)
    seen: dict[str, object] = {
        "copies": [asdict(one) for one in stream.copies],
        "waiting": [one.server for one in stream.copies if one.waiting],
        "last": {"nats-0": 14, "nats-1": 12},
    }
    self.note(stream.name, "seen", seen)
    self.note(stream.name, "secured", {"folder": "/rescue/KV_kept", "servers": ["nats-0", "nats-1", "nats-2"]})
    self.note(stream.name, "mending again", {"why": "a list that stayed short"})
    self.note(stream.name, "led", {"leader": "nats-1", "taken_out": ["nats-0", "nats-2"], "kept": True})
    self.note(stream.name, service.SHORT, {"records": 2, "subjects": 1, "first": ["one"], "alert": True})
    said = {key: value for key, value in asdict(done).items() if key not in ("stream", "copies")}
    self.note(stream.name, "mended", said)
    return done


def repaired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: Answers) -> Keeper:
    """A keeper that mended its one kept stream and opened the gate, on a connection that takes its writes."""

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    keeper = Keeper(settings(tmp_path))
    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(Keeper, "prune", lambda self, name: None)
    looks(monkeypatch, down(), down(), LED, LED)
    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, client), now))
    return keeper


class Deaf(Answers):
    """Takes every write but the first `deaf` writes of the record, which the servers never answer."""

    def __init__(self, deaf: int) -> None:
        super().__init__()
        self.deaf = deaf

    async def request(self, subject: str, data: bytes, **options: object) -> SimpleNamespace:
        if subject == RECORD and self.deaf:
            self.deaf -= 1
            raise NoAnswer
        return await super().request(subject, data, **options)


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_record_lies_beside_the_gate_under_the_key_the_hub_reads(tmp_path: Path) -> None:
    held = settings(tmp_path)

    assert held.gate_subject == f"$KV.{BUCKET}.{GATE}"
    assert held.record_subject == f"$KV.{BUCKET}.{outages.KEEPER_KEY}" == RECORD


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_keeper_leaves_the_lines_of_its_repair_beside_the_gate_once_it_opened_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Answers()

    repaired(tmp_path, monkeypatch, client)

    assert [subject for subject, _ in client.written] == [RECORD]
    lines = json.loads(client.written[0][1])
    assert [(line["stream"], line["step"], line["details"]) for line in lines] == [
        ("KV_kept", "seen", "waiting nats-0 nats-1 nats-2, last nats-0 14 nats-1 12"),
        ("KV_kept", "led", "leader nats-1, taken out nats-0 nats-2, kept yes"),
        ("KV_kept", service.SHORT, "records 2, subjects 1, first one"),
        (
            "KV_kept",
            "mended",
            "began 20261227T030000Z, leader nats-1, taken out nats-0 nats-2, kept yes, floor 14, written 3, raced 0, "
            "filled 0, seconds 0.0",
        ),
        (*OPENED, ""),
    ]
    assert all(set(line) == {"at", "stream", "step", "details"} for line in lines)
    assert all(datetime.fromisoformat(line["at"]).tzinfo is not None for line in lines)
    assert journal(tmp_path)[-1] == OPENED
    assert not (tmp_path / "rescue" / service.RECORD_OWED).exists()


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_a_record_the_servers_do_not_take_is_told_once_and_left_at_a_later_look_with_the_gate_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, owed = Deaf(2), tmp_path / "rescue" / service.RECORD_OWED

    keeper = repaired(tmp_path, monkeypatch, client)

    assert client.written == [] and owed.exists()
    assert not (tmp_path / "rescue" / service.GATE).exists() and keeper.held_gate is None
    asyncio.run(keeper.tick(cast(Client, client), 8.0))
    assert client.written == [] and owed.exists()
    asyncio.run(keeper.tick(cast(Client, client), 13.0))
    assert [subject for subject, _ in client.written] == [RECORD] and not owed.exists()
    assert json.loads(client.written[0][1])[-1]["step"] == "opened"
    told = [line for line in (tmp_path / "rescue" / "journal.jsonl").read_text().splitlines() if "not written" in line]
    assert len(told) == 1 and journal(tmp_path)[-2:] == [OPENED, ("KV_swarm-records", "record not written")]
    assert "TimeoutError" in json.loads(told[0])["why"]


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_a_keeper_that_ended_with_its_record_owed_leaves_it_at_its_first_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keeper(settings(tmp_path)).note(*OPENED)
    (tmp_path / "rescue" / service.RECORD_OWED).touch()
    keeper, client = Keeper(settings(tmp_path)), Answers()
    looks(monkeypatch, LED)

    asyncio.run(keeper.tick(cast(Client, client), 0.0))

    assert [subject for subject, _ in client.written] == [RECORD]
    assert [(line["stream"], line["step"]) for line in json.loads(client.written[0][1])] == [OPENED]
    assert not (tmp_path / "rescue" / service.RECORD_OWED).exists()


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_record_holds_the_newest_lines_only_and_each_in_few_words(tmp_path: Path) -> None:
    keeper = Keeper(settings(tmp_path))
    for number in range(service.MOST_RECORDED + 30):
        keeper.note("KV_kept", "stopped", {"why": f"{number} " + "a long reason " * 60, "alert": True})

    lines = keeper.record()

    assert len(lines) == service.MOST_RECORDED
    assert [line["details"].split()[1] for line in lines[:2]] == ["30", "31"]
    assert all(len(line["details"]) == service.MOST_CHARS for line in lines)


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_a_line_of_the_journal_with_values_of_any_kind_is_told_as_it_reads(tmp_path: Path) -> None:
    keeper = Keeper(settings(tmp_path))

    keeper.note("KV_kept", "stopped", {"why": None, "held": {"applied": None, "first": ["a", 2]}, "alert": True})

    assert keeper.record()[-1]["details"] == "why None, held applied None first a 2"


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_line_seen_of_a_repair_names_the_copies_that_wait_and_the_record_tells_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(service, "SETTLE_S", 0.0)
    keeper = Keeper(settings(tmp_path))
    waits, stands = watch.Copy("nats-0", 5, 1, 14, True, 0, 9), watch.Copy("nats-1", 5, 1, 12)
    stream = watch.Stream("KV_kept", "$G", 3, (waits, stands, replace(waits, server="nats-2")))

    with pytest.raises(service.CannotFinish):
        asyncio.run(keeper.repair(cast(Client, Answers()), stream))

    said = "waiting nats-0 nats-2, last nats-0 14 nats-1 12 nats-2 14"
    assert [(line["step"], line["details"]) for line in keeper.record()] == [("seen", said)]


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_record_is_owed_from_the_moment_the_gate_is_opened_before_the_held_gate_is_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keeper(settings(tmp_path)).remember(GATE_WAS)
    keeper, rescue = Keeper(settings(tmp_path)), tmp_path / "rescue"

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return mend.Record(GATE_WAS.subject, {}, service.HELD + b" since 20261227T030000Z")

    monkeypatch.setattr(mend, "last", last)

    assert asyncio.run(keeper.open(cast(Client, Answers())))

    assert (rescue / service.RECORD_OWED).exists() and not (rescue / service.GATE).exists()
