import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.events import nkey
from scripts.stream_keeper import alone, lead, mend, rights, service, watch
from scripts.stream_keeper.service import REPAIR_STEPS, STOPPED, Keeper, Settings


def settings(tmp_path: Path) -> Settings:
    held = {
        "url": "nats://127.0.0.1:1",
        "monitors": {"nats-0": "http://127.0.0.1:9"},
        "stores": {"nats-0": str(tmp_path / "store")},
        "streams": ["KV_kept"],
        "rescue": str(tmp_path / "rescue"),
        "binary": "nats-server",
        "leaderless_s": 3,
        "memory": 0,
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


@pytest.mark.feature("keeper-waits-without-scheduler")
def test_the_keeper_looks_again_after_each_wait_whatever_fails_in_between(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks, waits, asked, closed = list[float](), list[float](), list[str](), list[bool]()
    told = list[dict[str, object]]()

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

    async def wait(delay: float, *, start_scheduler: bool) -> None:
        assert not start_scheduler
        waits.append(delay)
        if len(waits) == 3:
            raise Ended

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(service, "AGAIN_S", 0.01)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr(service, "scheduled_wait", wait)

    with pytest.raises(Ended):
        asyncio.run(service.run(replace(settings(tmp_path), tick_s=0.01, machine="worker-9"), told.append))

    assert asked == ["nats://127.0.0.1:1"] * 2 and waits == [0.01] * 3 and len(looks) == 3 and closed == [True]
    started = told[0]
    assert (started["step"], started["look_only"], started["keeps"]) == ("started", False, service.KEEPS)
    assert "streams" not in started and "more than one copy" in service.KEEPS
    assert (started["machine"], started["rescue"]) == ("worker-9", str(tmp_path / "rescue"))
    assert cast(int, started["rescue_bytes"]) >= cast(int, started["rescue_free"]) > 0
    refused = ("", "no server takes the keeper's connection")
    assert journal(tmp_path) == [("", "started"), refused, ("", "look failed")]


@pytest.mark.feature("keeper-waits-without-scheduler")
def test_the_keeper_waits_between_looks_without_starting_a_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks, starts, closed = list[float](), list[bool](), list[bool]()
    held = replace(settings(tmp_path), tick_s=0.01)

    class Connection:
        async def connect(self, url: str, **options: object) -> None:
            pass

        async def close(self) -> None:
            closed.append(True)

    async def look(self: Keeper, client: Connection, now: float) -> list[object]:
        looks.append(now)
        if len(looks) == 3:
            raise asyncio.CancelledError
        return []

    def start() -> bool:
        starts.append(True)
        return True

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", start)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.run(held, lambda line: None))

    assert len(looks) == 3 and closed == [True]
    assert all(later - earlier >= held.tick_s for earlier, later in zip(looks, looks[1:]))
    assert starts == []


GATE_WAS = mend.Record("$KV.swarm-records._gate", {}, b"records since the start")


class Answers:
    """A connection that answers every write with a sequence and remembers what was written."""

    def __init__(self) -> None:
        self.written = list[tuple[str, bytes]]()
        self.headers = list[object]()

    async def request(self, subject: str, data: bytes, **options: object) -> SimpleNamespace:
        if subject == rights.OWN:
            return SimpleNamespace(data=b"{}")
        self.written.append((subject, data))
        self.headers.append(options.get("headers"))
        return SimpleNamespace(data=b'{"seq": 9}')


def looks(monkeypatch: pytest.MonkeyPatch, *views: watch.View) -> None:
    left = list(views)
    monkeypatch.setattr(watch, "read", lambda monitors: left.pop(0))


def down(seen: int = 3) -> watch.View:
    """The kept stream without a leader, `seen` of its three copies on the pages that answer."""
    names = ("nats-0", "nats-1", "nats-2")
    copies = tuple(watch.Copy(server, 5, 1, 14, True, 0, 9) for server in names[:seen])
    return watch.View({"KV_kept": watch.Stream("KV_kept", "$G", 3, copies)}, "nats-0", names[seen:])


def journal(tmp_path: Path) -> list[tuple[str, str]]:
    lines = (tmp_path / "rescue" / "journal.jsonl").read_text().splitlines()
    return [(json.loads(line)["stream"], json.loads(line)["step"]) for line in lines]


def test_the_time_without_a_leader_counts_only_while_every_copy_is_in_sight_and_a_longer_wait_is_told_once(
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
    looks(monkeypatch, down(2), down(2), down(2), down(), down(), down())

    for now in (0.0, 50.0, 55.0, 60.0, 62.0, 63.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert repaired == [63.0]
    assert journal(tmp_path) == [("", "silent"), ("KV_kept", "waits"), ("KV_swarm-records", "opened")]


def test_a_repair_that_fails_before_any_copy_is_taken_out_is_tried_again_and_told_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, tried = Keeper(settings(tmp_path)), list[float]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        tried.append(now)
        raise OSError("the file server beside nats-1 does not listen yet")

    monkeypatch.setattr(Keeper, "repair", repair)
    looks(monkeypatch, *[down()] * 5)

    for now in (0.0, 3.0, 4.0, 6.0, 9.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert tried == [3.0, 9.0] and not keeper.stopped("KV_kept")
    assert journal(tmp_path) == [("KV_kept", "not begun")]


def test_a_repair_that_fails_in_any_way_after_a_copy_was_taken_out_stops_its_stream_with_the_gate_left_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, client, tried = Keeper(settings(tmp_path)), Answers(), list[str]()
    keeper.remember(GATE_WAS)

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        tried.append(stream.name)
        self.changed = True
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
    for stream, step in (("KV_kept", "seen"), ("KV_kept", "begun"), ("KV_other", "seen"), ("KV_other", "secured")):
        first.note(stream, step)
    with (tmp_path / "rescue" / "journal.jsonl").open("a") as cut_off:
        cut_off.write('{"at": "2026-12-27T03:00:0')

    again = Keeper(both)

    assert again.stopped("KV_kept") and not again.stopped("KV_other")
    assert "after the step begun" in json.loads((tmp_path / "rescue" / "KV_kept" / STOPPED).read_text())["why"]
    assert Keeper(both).unfinished() == {}


@pytest.mark.parametrize("last", ["lowered", "raised"])
def test_a_repair_the_keeper_ended_in_with_its_stream_set_to_one_copy_names_that_step_when_it_starts_again(
    tmp_path: Path, last: str
) -> None:
    first = Keeper(settings(tmp_path))
    for step in REPAIR_STEPS[: REPAIR_STEPS.index(last) + 1]:
        first.note("KV_kept", step)

    again = Keeper(settings(tmp_path))

    assert again.stopped("KV_kept")
    assert f"after the step {last}" in json.loads((tmp_path / "rescue" / "KV_kept" / STOPPED).read_text())["why"]


def test_a_gate_held_before_the_keeper_ended_is_opened_as_it_stood_once_every_stream_leads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    was = replace(GATE_WAS, headers={"KV-Operation": "PUT", "Nats-Expected-Last-Subject-Sequence": "7"})
    Keeper(settings(tmp_path)).remember(was)
    keeper, client = Keeper(settings(tmp_path)), Answers()
    held = mend.Record(GATE_WAS.subject, {}, service.HELD + b" since 20261227T030000Z")

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return held

    monkeypatch.setattr(mend, "last", last)
    looks(monkeypatch, watch.View({}, "nats-0", ()), watch.View({}, "nats-0", ()))

    asyncio.run(keeper.tick(cast(Client, client), 0.0))
    asyncio.run(keeper.tick(cast(Client, client), 5.0))

    assert client.written[0] == (GATE_WAS.subject, GATE_WAS.data) and client.headers[0] == {"KV-Operation": "PUT"}
    assert [subject for subject, _ in client.written] == [GATE_WAS.subject, keeper.settings.record_subject]
    assert journal(tmp_path) == [("KV_swarm-records", "opened")]
    assert not (tmp_path / "rescue" / service.GATE).exists() and keeper.held_gate is None


def test_a_line_of_the_journal_starts_on_its_own_line_after_one_that_was_cut_off(tmp_path: Path) -> None:
    keeper = Keeper(settings(tmp_path))
    (tmp_path / "rescue" / "journal.jsonl").write_text('{"at": "2026-12-27T03:00:0')

    keeper.note("KV_kept", "seen")

    lines = (tmp_path / "rescue" / "journal.jsonl").read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[1])["step"] == "seen"


def test_the_floor_is_the_last_record_of_the_copy_that_leads_and_a_leader_without_a_copy_stops_the_repair() -> None:
    helds = {"nats-1": 100, "nats-2": 90}

    assert service.floor_of(lead.Led("nats-1", ("nats-0",), True), helds) == 100
    assert service.floor_of(lead.Led("nats-3", ("nats-0", "nats-1", "nats-2"), False), helds) == 0
    with pytest.raises(service.CannotFinish, match="nats-3 leads and no copy of it was secured"):
        service.floor_of(lead.Led("nats-3", ("nats-0",), True), helds)


def test_a_waiting_copy_is_read_as_it_stood_before_its_server_started_and_a_standing_one_as_it_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = list[Path]()

    def secure(source: Path, into: Path, account: str, stream: str) -> Path:
        asked.append(source)
        return into

    monkeypatch.setattr(alone, "secure", secure)
    lives = {f"nats-{number}": f"/live/{number}" for number in range(3)}
    befores = {"nats-0": str(tmp_path / "b0"), "nats-1": str(tmp_path / "b1"), "nats-2": str(tmp_path / "b2")}
    for kept in ("b0/20261227T040000Z", "b0/20261227T040100Z", "b2/20261227T040000Z"):
        (tmp_path / kept / "jetstream" / "$G" / "streams" / "KV_kept").mkdir(parents=True)
    keeper = Keeper(replace(settings(tmp_path), stores=lives, befores=befores))
    waits = [watch.Copy(server, 5, 1, 14, True, 0, 9) for server in ("nats-0", "nats-1")]
    stream = watch.Stream("KV_kept", "$G", 3, (*waits, watch.Copy("nats-2", 5, 1, 9, False, 9, 9)))

    found = keeper.secure(stream, tmp_path / "run")

    assert sorted(found) == ["nats-0@20261227T040000Z", "nats-0@20261227T040100Z", "nats-1", "nats-2"]
    assert asked == [
        tmp_path / "b0" / "20261227T040000Z",
        tmp_path / "b0" / "20261227T040100Z",
        Path("/live/1"),
        Path("/live/2"),
    ]


def by_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: dict[str, list[str]]) -> tuple[Keeper, list[object]]:
    """A keeper whose three stores are named by urls of file servers that hold the given copies from before a start;
    what it asks of them is written down."""
    asked = list[object]()

    def fetch(url: str, token: str, account: str, stream: str, into: Path, kept_name: str = "") -> Path:
        asked.append((url, token, kept_name))
        return into

    def settle(url: str, token: str) -> None:
        asked.append(url)
        if url not in kept:
            raise OSError("no answer")

    monkeypatch.setattr(service.files, "fetch", fetch)
    monkeypatch.setattr(service.files, "kept_at", lambda url, token, account, stream: kept.get(url, []))
    monkeypatch.setattr(service.files, "settle", settle)
    monkeypatch.setattr(alone, "stand_alone", lambda store: [])
    (tmp_path / "token").write_text("the token\n")
    stores = {f"nats-{number}": f"http://files-{number}" for number in range(3)}
    return Keeper(replace(settings(tmp_path), stores=stores, token_file=str(tmp_path / "token"))), asked


def test_a_waiting_copy_of_a_store_named_by_a_url_is_fetched_as_it_stood_before_its_server_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, asked = by_url(tmp_path, monkeypatch, {"http://files-0": ["A", "B"], "http://files-2": ["C"]})
    waits = [watch.Copy(server, 5, 1, 14, True, 0, 9) for server in ("nats-0", "nats-1")]
    stream = watch.Stream("KV_kept", "$G", 3, (*waits, watch.Copy("nats-2", 5, 1, 9, False, 9, 9)))

    found = keeper.secure(stream, tmp_path / "run")

    assert found == {name: tmp_path / "run" / name for name in ("nats-0@A", "nats-0@B", "nats-1", "nats-2")}
    assert asked == [
        ("http://files-0", "the token", "A"),
        ("http://files-0", "the token", "B"),
        ("http://files-1", "the token", ""),
        ("http://files-2", "the token", ""),
    ]


def test_once_every_stream_leads_each_file_server_is_told_once_and_one_that_gives_no_answer_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, asked = by_url(tmp_path, monkeypatch, {"http://files-0": [], "http://files-1": []})

    keeper.settled()
    keeper.settled()

    assert asked == ["http://files-0", "http://files-1", "http://files-2", "http://files-2"]
    leaderless = watch.View({"KV_kept": watch.Stream("KV_kept", "$G", 3, ())}, "nats-0")
    monkeypatch.setattr(watch, "read", lambda monitors: leaderless)
    asyncio.run(keeper.tick(cast(Client, Answers()), 0.0))
    asked.clear()

    keeper.settled()

    assert asked == ["http://files-0", "http://files-1", "http://files-2"]


def test_a_stream_made_anew_that_can_not_start_above_the_lost_sequences_stops_the_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(client: Answers, subject: str, body: dict[str, int]) -> dict[str, object]:
        raise mend.Refused(f"{subject}: {body}")

    monkeypatch.setattr(mend, "ask", refused)

    with pytest.raises(mend.Refused, match="STREAM.PURGE.KV_kept: {'seq': 15}"):
        asyncio.run(Keeper(settings(tmp_path)).anew(cast(Client, Answers()), "KV_kept", 14))


@pytest.mark.feature("stream-keeper-looks-until-told-to-act")
def test_a_keeper_that_only_looks_writes_down_once_what_it_would_repair_and_asks_no_server_for_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    acting, asked = by_url(tmp_path, monkeypatch, {})
    told = list[dict[str, object]]()
    keeper = Keeper(replace(acting.settings, look_only=True, lead_on="nats-1"), told.append)
    client, done = Answers(), list[str]()

    async def repair(self: Keeper, client: Answers, stream: watch.Stream) -> service.Outcome:
        done.append(f"{stream.name} repaired")
        return service.Outcome(stream.name, "20261227T030000Z")

    async def hand(client: Answers, monitors: object, name: str, server: str) -> bool:
        done.append(f"{name} handed to {server}")
        return True

    copies = down().streams["KV_kept"].copies
    led = watch.View({"KV_kept": watch.Stream("KV_kept", "$G", 3, copies, "nats-0")}, "nats-0")
    monkeypatch.setattr(Keeper, "repair", repair)
    monkeypatch.setattr(lead, "hand", hand)
    looks(monkeypatch, down(), down(), down(), led, down(), down())

    for now in (0.0, 3.0, 4.0, 5.0, 6.0, 9.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert (done, client.written, asked) == ([], [], [])
    assert journal(tmp_path) == [("KV_kept", "would repair"), ("KV_kept", "would repair")]
    first = json.loads((tmp_path / "rescue" / "journal.jsonl").read_text().splitlines()[0])
    assert [one["server"] for one in first["copies"]] == ["nats-0", "nats-1", "nats-2"]
    assert told[0] == {"step": "first look", "leaders": {"KV_kept": ""}, "silent": [], "history": []}
    assert [line["step"] for line in told] == ["first look", "rights read", "would repair", "would repair"]


def test_settings_that_name_no_address_take_the_address_and_the_login_of_the_swarm_from_the_environment(
    tmp_path: Path,
) -> None:
    login = nkey.creds("a.b.c", nkey.create(nkey.USER).seed)
    environ = {"AGENTIHOOKS_BUS_URL": "tls://bus.example:4222", "AGENTIHOOKS_BUS_CREDENTIALS": login}
    named = settings(tmp_path)
    held = json.loads((tmp_path / "settings.json").read_text())
    (tmp_path / "bare.json").write_text(json.dumps({key: value for key, value in held.items() if key != "url"}))

    signed = Settings.load(tmp_path / "bare.json", environ)

    assert signed.url == "tls://bus.example:4222" and signed.connect["user_jwt_cb"]() == b"a.b.c"
    assert Settings.load(tmp_path / "settings.json", environ) == named and named.connect == {}
    assert Settings.load(tmp_path / "bare.json", {**environ, "AGENTIHOOKS_KEEPER_MACHINE": "worker-9"}).machine == (
        "worker-9"
    )
    with pytest.raises(ValueError, match="AGENTIHOOKS_BUS_URL"):
        Settings.load(tmp_path / "bare.json", {})
