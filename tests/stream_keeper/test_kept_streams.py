import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import lead, mend, service, watch
from scripts.stream_keeper.service import Keeper, Settings
from tests.stream_keeper.test_service import GATE_WAS, Answers, journal, looks, settings

SERVERS = ("nats-1", "nats-2", "nats-3")
HELD = mend.Record(GATE_WAS.subject, {}, service.HELD + b" since 20261227T030000Z")


def stream(name: str, wanted: int = 3, leader: str = "", seen: int | None = None) -> watch.Stream:
    holders = SERVERS[: wanted if seen is None else seen]
    copies = tuple(watch.Copy(server, 5, 1, 14, not leader, 0, 9) for server in holders)
    return watch.Stream(name, "$G", wanted, copies, leader)


def view(*streams: watch.Stream, silent: tuple[str, ...] = ()) -> watch.View:
    return watch.View({one.name: one for one in streams}, "nats-1", silent)


def lines(tmp_path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (tmp_path / "rescue" / "journal.jsonl").read_text().splitlines()]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_the_keeper_repairs_every_stream_with_more_than_one_copy_whatever_its_settings_name(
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
    seen = view(
        stream("KV_kept", leader="nats-1"),
        stream("KV_hub-leases"),
        stream("AGENTIHOOKS_EVENTS", wanted=2),
        stream("KV_single", wanted=1),
    )
    looks(monkeypatch, seen, seen)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert keeper.settings.streams == ("KV_kept",)
    assert repaired == ["AGENTIHOOKS_EVENTS", "KV_hub-leases"]
    assert journal(tmp_path) == [("KV_swarm-records", "opened")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_keeper_that_only_looks_names_every_such_stream_at_its_first_look_and_when_it_would_repair_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    seen = view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases"), stream("KV_single", wanted=1))
    looks(monkeypatch, seen, seen)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    leaders = {"KV_hub-leases": "", "KV_kept": "nats-1"}
    assert told[0] == {"step": "first look", "leaders": leaders, "silent": [], "history": []}
    assert journal(tmp_path) == [("KV_hub-leases", "would repair")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_stream_that_gains_its_second_copy_between_two_looks_is_kept_from_that_look_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True))
    alone, copied = view(stream("KV_grown", wanted=1)), view(stream("KV_grown"))
    looks(monkeypatch, alone, alone, copied, copied)

    for now in (0.0, 10.0, 20.0, 23.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert keeper.since == {"KV_grown": 20.0}
    assert journal(tmp_path) == [("KV_grown", "would repair")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_settings_that_name_no_streams_are_read_and_name_none(tmp_path: Path) -> None:
    named = settings(tmp_path)
    held = json.loads((tmp_path / "settings.json").read_text())
    (tmp_path / "bare.json").write_text(json.dumps({key: value for key, value in held.items() if key != "streams"}))

    assert Settings.load(tmp_path / "bare.json") == replace(named, streams=())


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_silent_server_and_a_led_stream_with_a_copy_out_of_sight_are_written_down_once_with_their_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True))
    short = view(stream("KV_kept", leader="nats-1", seen=2), silent=("nats-3",))
    whole = view(stream("KV_kept", leader="nats-1"))
    looks(monkeypatch, short, short, short, whole, short, short)

    for now in (0.0, 2.0, 3.0, 4.0, 5.0, 9.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert journal(tmp_path) == [("", "silent"), ("KV_kept", "copies out of sight")] * 2
    silent, unseen = lines(tmp_path)[:2]
    assert (silent["server"], silent["alert"]) == ("nats-3", True)
    assert (unseen["seen"], unseen["wanted"], unseen["silent"]) == (["nats-1", "nats-2"], 3, ["nats-3"])
    assert unseen["alert"] is True


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_the_lead_is_handed_only_for_the_streams_the_settings_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, handed = Keeper(replace(settings(tmp_path), lead_on="nats-2")), list[tuple[str, str]]()

    async def hand(client: Answers, monitors: object, name: str, server: str) -> bool:
        handed.append((name, server))
        return True

    monkeypatch.setattr(lead, "hand", hand)
    looks(monkeypatch, view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases", leader="nats-1")))

    asyncio.run(keeper.tick(cast(Client, Answers()), 0.0))

    assert handed == [("KV_kept", "nats-2")]
    assert journal(tmp_path) == [("KV_kept", "lead handed")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_stopped_stream_the_settings_do_not_name_keeps_the_gate_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keeper(settings(tmp_path)).remember(GATE_WAS)
    keeper, client = Keeper(settings(tmp_path)), Answers()
    keeper.stop("KV_hub-leases", "a step did not end as expected")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return HELD

    monkeypatch.setattr(mend, "last", last)
    looks(monkeypatch, view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases", leader="nats-2")))

    asyncio.run(keeper.tick(cast(Client, client), 0.0))

    assert client.written == [] and (tmp_path / "rescue" / service.GATE).exists()
    assert journal(tmp_path) == [("KV_hub-leases", "stopped")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_repair_of_a_stream_the_settings_do_not_name_that_the_keeper_ended_in_is_stopped_at_its_start(
    tmp_path: Path,
) -> None:
    first = Keeper(settings(tmp_path))
    for step in ("seen", "begun"):
        first.note("KV_hub-leases", step)

    again = Keeper(settings(tmp_path))

    assert again.stopped("KV_hub-leases") and again.unfinished() == {}
