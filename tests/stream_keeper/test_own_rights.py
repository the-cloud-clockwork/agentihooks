import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from nats.aio.client import Client
from nats.errors import TimeoutError as NoAnswer

from scripts.stream_keeper import mend, rights, service, watch
from scripts.stream_keeper.service import Keeper
from tests.stream_keeper.test_kept_streams import lines, stream, view
from tests.stream_keeper.test_service import GATE_WAS, Answers, journal, looks, settings

LEASES, NAMES = "KV_hub-leases", "KV_names"
SUBJECTS = {LEASES: ["$KV.hub-leases.>"], NAMES: ["$KV.names.>"]}
PURGE = f"$JS.API.STREAM.PURGE.{LEASES}"
SHORT = [one for one in rights.publishes(SUBJECTS) if one != PURGE]


class Told(Answers):
    """A connection whose server names the login's rights, or does not answer that ask."""

    def __init__(self, allowed: list[str] | None, denied: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.allowed, self.denied, self.asked = allowed, denied, 0

    async def request(self, subject: str, data: bytes, **options: object) -> SimpleNamespace:
        if subject != rights.OWN:
            return await super().request(subject, data, **options)
        self.asked += 1
        if self.allowed is None:
            raise NoAnswer
        publish = {"allow": self.allowed} | ({"deny": list(self.denied)} if self.denied else {})
        may = {"publish": publish, "subscribe": {"allow": ["_INBOX.>"]}}
        return SimpleNamespace(data=json.dumps({"data": {"user": "keeper", "permissions": may}}).encode())


def of(name: str, leader: str = "", history: bool = False) -> watch.Stream:
    subjects = {"subjects": SUBJECTS.get(name, [f"{name.lower()}.>"])}
    return replace(stream(name, leader=leader), settings=subjects, history=history)


def acting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Keeper, list[str]]:
    keeper, repaired = Keeper(settings(tmp_path)), list[str]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        repaired.append(stream.name)
        return service.Outcome(stream.name, "20261228T200000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return GATE_WAS

    monkeypatch.setattr(mend, "last", last)
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(Keeper, "prune", lambda self, name: None)
    return keeper, repaired


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_keeper_that_acts_refuses_a_stream_its_login_may_not_repair_before_anything_is_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = acting(tmp_path, monkeypatch)
    client = Told(SHORT)
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut, cut)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert repaired == [NAMES, NAMES]
    assert journal(tmp_path) == [(LEASES, "rights short"), (LEASES, "refused")]
    short, refused = lines(tmp_path)
    assert (short["lacks"], short["first"], short["alert"]) == (1, PURGE, True)
    assert (refused["why"], refused["lacks"], refused["first"], refused["alert"]) == (service.RIGHTS, 1, PURGE, True)
    assert client.written == [] and client.asked == 1


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_keeper_that_acts_refuses_a_stream_whose_repair_a_denied_subject_keeps_its_login_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = acting(tmp_path, monkeypatch)
    client = Told(rights.publishes(SUBJECTS), denied=(PURGE,))
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert repaired == [NAMES]
    assert journal(tmp_path) == [(LEASES, "rights short"), (LEASES, "refused")]
    short, refused = lines(tmp_path)
    assert (short["lacks"], short["first"], refused["first"]) == (1, PURGE, PURGE)
    assert client.written == []


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_keeper_with_every_right_repairs_both_streams_and_opens_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = acting(tmp_path, monkeypatch)
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Told(rights.publishes(SUBJECTS))), now))

    assert repaired == [LEASES, NAMES]
    assert journal(tmp_path) == [("KV_swarm-records", "opened")]


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_keeper_that_only_looks_names_once_the_led_stream_its_login_could_not_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True), lambda said: None)
    client = Told(SHORT)
    led = view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"), of("AGENTIHOOKS_EVENTS", "nats-1", True))
    looks(monkeypatch, led, led, led, led)

    for now in (0.0, 3.0, 8.0, 13.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert journal(tmp_path) == [(LEASES, "rights short")]
    (short,) = lines(tmp_path)
    assert (short["lacks"], short["first"], short["alert"]) == (1, PURGE, True)
    assert client.asked == 1


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_keeper_that_only_looks_would_refuse_a_stream_without_a_leader_that_its_login_may_not_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True), lambda said: None)
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Told(SHORT)), now))

    assert sorted(journal(tmp_path)) == [(LEASES, "rights short"), (LEASES, "would refuse"), (NAMES, "would repair")]
    would = next(line for line in lines(tmp_path) if line["step"] == "would refuse")
    assert (would["why"], would["alert"]) == (service.RIGHTS, True)


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_rights_that_can_not_be_read_are_said_once_and_the_keeper_repairs_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = acting(tmp_path, monkeypatch)
    client = Told(None)
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert repaired == [LEASES, NAMES]
    assert journal(tmp_path) == [("", "rights unread"), ("KV_swarm-records", "opened")]
    unread = lines(tmp_path)[0]
    assert unread["alert"] is True and str(unread["why"]).startswith(rights.OWN)
    assert client.asked == 2


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_the_rights_are_read_again_when_the_kept_streams_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True), lambda said: None)
    client = Told(rights.publishes(SUBJECTS))
    one, both = view(of(LEASES, leader="nats-1")), view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"))
    looks(monkeypatch, one, one, both, both)

    for now in (0.0, 3.0, 8.0, 13.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert client.asked == 2 and not (tmp_path / "rescue" / "journal.jsonl").exists()


def read(told: list[dict[str, object]]) -> list[dict[str, object]]:
    return [line for line in told if line["step"] == "rights read"]


@pytest.mark.feature("keeper-says-its-rights-are-read")
def test_a_keeper_says_once_on_its_log_that_its_rights_are_read_and_that_no_stream_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    client = Told(rights.publishes(SUBJECTS))
    led = view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"))
    looks(monkeypatch, led, led, led)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert [line["step"] for line in told] == ["first look", "rights read"]
    assert told[1] == {"step": "rights read", "streams": 2, "short": 0}
    assert not (tmp_path / "rescue" / "journal.jsonl").exists()


@pytest.mark.feature("keeper-says-its-rights-are-read")
def test_the_line_of_rights_read_counts_the_streams_its_login_could_not_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    led = view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"), of("AGENTIHOOKS_EVENTS", "nats-1", True))
    looks(monkeypatch, led)

    asyncio.run(keeper.tick(cast(Client, Told(SHORT)), 0.0))

    assert read(told) == [{"step": "rights read", "streams": 3, "short": 1}]


@pytest.mark.feature("keeper-says-its-rights-are-read")
def test_rights_read_is_said_when_an_ask_that_failed_is_answered_and_again_when_the_kept_streams_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    client = Told(None)
    one, both = view(of(LEASES, leader="nats-1")), view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"))
    looks(monkeypatch, one, one, both, both)

    asyncio.run(keeper.tick(cast(Client, client), 0.0))
    said_while_unread = read(told)
    client.allowed = rights.publishes(SUBJECTS)
    for now in (3.0, 6.0, 9.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert said_while_unread == []
    assert read(told) == [
        {"step": "rights read", "streams": 1, "short": 0},
        {"step": "rights read", "streams": 2, "short": 0},
    ]


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_rights_that_one_ask_did_not_bring_are_asked_again_before_a_stream_is_due_and_refuse_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, repaired = acting(tmp_path, monkeypatch)
    client = Told(None)
    cut = view(of(LEASES), of(NAMES))
    looks(monkeypatch, cut, cut, cut)

    asyncio.run(keeper.tick(cast(Client, client), 0.0))
    client.allowed = SHORT
    asyncio.run(keeper.tick(cast(Client, client), 2.0))
    asked_early = client.asked
    asyncio.run(keeper.tick(cast(Client, client), 3.0))

    assert (asked_early, client.asked, repaired) == (1, 2, [NAMES])
    assert journal(tmp_path) == [("", "rights unread"), (LEASES, "refused")]
    assert client.written == []


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_rights_unread_is_said_once_for_as_long_as_it_lasts_and_again_after_they_were_read_in_between(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(replace(settings(tmp_path), look_only=True), lambda said: None)
    client = Told(None)
    one, both = view(of(LEASES, leader="nats-1")), view(of(LEASES, leader="nats-1"), of(NAMES, leader="nats-2"))
    looks(monkeypatch, one, one, one, both)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, client), now))
    said_while_unread = journal(tmp_path)
    client.allowed = rights.publishes(SUBJECTS)
    asyncio.run(keeper.tick(cast(Client, client), 6.0))
    client.allowed = None
    asyncio.run(keeper.tick(cast(Client, client), 7.0))

    assert client.asked == 4
    assert said_while_unread == [("", "rights unread")]
    assert journal(tmp_path) == [("", "rights unread"), ("", "rights unread")]
