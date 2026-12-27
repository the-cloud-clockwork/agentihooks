import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import alone, lead, mend, service, watch
from scripts.stream_keeper.service import STOPPED, Keeper, Settings


def settings(tmp_path: Path) -> Settings:
    held = {
        "url": "nats://127.0.0.1:1",
        "monitors": {"nats-0": "http://127.0.0.1:9"},
        "stores": {"nats-0": str(tmp_path / "store")},
        "streams": ["KV_kept"],
        "rescue": str(tmp_path / "rescue"),
        "binary": "nats-server",
        "leaderless_s": 3,
    }
    (tmp_path / "settings.json").write_text(json.dumps(held))
    return Settings.load(tmp_path / "settings.json")


def test_the_settings_are_read_from_a_file_and_the_journal_is_kept_in_the_rescue_folder(tmp_path: Path) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(settings(tmp_path), told.append)

    keeper.note("KV_kept", "seen", {"copies": 2})

    assert keeper.settings.streams == ("KV_kept",) and keeper.settings.rescue == tmp_path / "rescue"
    assert (keeper.settings.leaderless_s, keeper.settings.gate_subject) == (3, "$KV.swarm-records._gate")
    line = json.loads((tmp_path / "rescue" / "journal.jsonl").read_text())
    assert told == [line] and (line["stream"], line["step"], line["copies"]) == ("KV_kept", "seen", 2)


def test_only_the_last_runs_of_secured_copies_are_kept_and_a_stopped_stream_is_known(tmp_path: Path) -> None:
    keeper = Keeper(settings(tmp_path))
    runs = tmp_path / "rescue" / "KV_kept"
    for name in ("20261226T230000Z", "20261226T231900Z", "20261227T010000Z"):
        (runs / name / "nats-0").mkdir(parents=True)

    assert not keeper.stopped("KV_kept")
    (runs / STOPPED).write_text("{}")
    keeper.prune("KV_kept")

    assert keeper.stopped("KV_kept")
    assert sorted(one.name for one in runs.iterdir()) == ["20261226T231900Z", "20261227T010000Z", STOPPED]


class Ended(Exception):
    """Ends the keeper's run from inside a wait."""


def test_the_keeper_looks_again_after_each_wait_of_the_scheduler_whatever_fails_in_between(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks, waits, asked, closed = list[float](), list[float](), list[str](), list[bool]()

    class Connection:
        async def connect(self, url: str, **options: object) -> None:
            asked.append(url)
            if len(asked) == 1:
                raise OSError("no server listens yet")

        async def close(self) -> None:
            closed.append(True)

    async def look(self: Keeper, client: Connection, now: float) -> list[object]:
        looks.append(now)
        if len(looks) < 3:
            raise ValueError("a page that is no page")
        return []

    async def wait(delay: float) -> None:
        waits.append(delay)
        if len(waits) == 1:
            raise OSError("the scheduler can not be looked at")
        if len(waits) == 3:
            raise Ended

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(service, "AGAIN_S", 0.01)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr(service, "scheduled_wait", wait)

    with pytest.raises(Ended):
        asyncio.run(service.run(replace(settings(tmp_path), tick_s=0.01), lambda _: None))

    assert asked == ["nats://127.0.0.1:1"] * 2 and waits == [0.01] * 3 and len(looks) == 3 and closed == [True]
    assert journal(tmp_path) == [("", "look failed")]


GATE_WAS = mend.Record("$KV.swarm-records._gate", {}, b"records since the start")


class Answers:
    """A connection that answers every write with a sequence and remembers what was written."""

    def __init__(self) -> None:
        self.written = list[tuple[str, bytes]]()

    async def request(self, subject: str, data: bytes, **options: object) -> SimpleNamespace:
        self.written.append((subject, data))
        return SimpleNamespace(data=b'{"seq": 9}')


def looks(monkeypatch: pytest.MonkeyPatch, *views: watch.View) -> None:
    left = list(views)
    monkeypatch.setattr(watch, "read", lambda monitors: left.pop(0))


def down(*silent: str) -> watch.View:
    copies = tuple(watch.Copy(server, 5, 1, 14, True, 0, 9) for server in ("nats-0", "nats-1", "nats-2"))
    return watch.View({"KV_kept": watch.Stream("KV_kept", "$G", "S-R3F-one", 3, copies)}, "nats-0", silent)


def journal(tmp_path: Path) -> list[tuple[str, str]]:
    lines = (tmp_path / "rescue" / "journal.jsonl").read_text().splitlines()
    return [(json.loads(line)["stream"], json.loads(line)["step"]) for line in lines]


def test_the_time_without_a_leader_counts_only_while_every_server_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = Keeper(settings(tmp_path)), list[float]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        repaired.append(now)
        return service.Outcome(stream.name, "20261227T030000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(Keeper, "prune", lambda self, name: None)
    looks(monkeypatch, down("nats-2"), down("nats-2"), down(), down(), down())

    for now in (0.0, 50.0, 60.0, 62.0, 63.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert repaired == [63.0]


def test_a_repair_that_fails_in_any_way_stops_its_stream_with_the_gate_left_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, client, tried = Keeper(settings(tmp_path)), Answers(), list[str]()
    keeper.remember(GATE_WAS)

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        tried.append(stream.name)
        raise TypeError("a page said something no one expected")

    monkeypatch.setattr(Keeper, "repair", repair)
    looks(monkeypatch, down(), down(), down())

    for now in (0.0, 5.0, 10.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert tried == ["KV_kept"] and keeper.stopped("KV_kept") and client.written == []
    assert journal(tmp_path) == [("KV_kept", "stopped")]
    assert Keeper(settings(tmp_path)).held_gate == GATE_WAS


def test_a_repair_the_keeper_ended_in_the_middle_of_is_stopped_when_it_starts_again(tmp_path: Path) -> None:
    both = replace(settings(tmp_path), streams=("KV_kept", "KV_other"))
    first = Keeper(both)
    for stream, step in (("KV_kept", "seen"), ("KV_kept", "secured"), ("KV_other", "seen"), ("KV_other", "mended")):
        first.note(stream, step)

    again = Keeper(both)

    assert again.stopped("KV_kept") and not again.stopped("KV_other")
    assert journal(tmp_path)[-1] == ("KV_kept", "stopped") and len(journal(tmp_path)) == 5
    assert "after the step secured" in json.loads((tmp_path / "rescue" / "KV_kept" / STOPPED).read_text())["why"]
    assert Keeper(both).unfinished() == {} and len(journal(tmp_path)) == 5


def test_a_gate_held_before_the_keeper_ended_is_opened_as_it_stood_once_every_stream_leads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keeper(settings(tmp_path)).remember(GATE_WAS)
    keeper, client = Keeper(settings(tmp_path)), Answers()
    held = mend.Record(GATE_WAS.subject, {}, service.HELD + b" since 20261227T030000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return held

    monkeypatch.setattr(mend, "last", last)
    looks(monkeypatch, watch.View({}, "nats-0", ()), watch.View({}, "nats-0", ()))

    asyncio.run(keeper.tick(cast(Client, client), 0.0))
    asyncio.run(keeper.tick(cast(Client, client), 5.0))

    assert client.written == [(GATE_WAS.subject, GATE_WAS.data)]
    assert journal(tmp_path) == [("KV_swarm-records", "opened")]
    assert not (tmp_path / "rescue" / service.GATE).exists() and keeper.held_gate is None


def test_the_floor_is_the_last_record_of_the_copy_that_leads_and_a_leader_without_a_copy_stops_the_repair() -> None:
    helds = {"nats-1": alone.Held(1, 100, {}), "nats-2": alone.Held(1, 90, {})}

    assert service.floor_of(lead.Led("nats-1", ("nats-0",), True), helds) == 100
    assert service.floor_of(lead.Led("nats-3", ("nats-0", "nats-1", "nats-2"), False), helds) == 0
    with pytest.raises(service.CannotFinish, match="nats-3 leads and no copy of it was secured"):
        service.floor_of(lead.Led("nats-3", ("nats-0",), True), helds)


def test_a_stream_made_anew_that_can_not_start_above_the_lost_sequences_stops_the_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(client: Answers, subject: str, body: dict[str, int]) -> dict[str, object]:
        raise mend.Refused(f"{subject}: {body}")

    monkeypatch.setattr(mend, "ask", refused)

    with pytest.raises(mend.Refused, match="STREAM.PURGE.KV_kept: {'seq': 15}"):
        asyncio.run(Keeper(settings(tmp_path)).anew(cast(Client, Answers()), "KV_kept", 14))
