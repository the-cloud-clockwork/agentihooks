import asyncio
import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import alone, lead, mend, service, watch
from scripts.stream_keeper.service import Keeper
from tests.stream_keeper.test_kept_streams import SERVERS, lines, stream, view
from tests.stream_keeper.test_service import Answers, journal, looks, settings

GATE = "$KV.swarm-records._gate"
K1, K2, K3 = "$KV.swarm-records.one", "$KV.swarm-records.two", "$KV.swarm-records.three"
RECORDS = watch.Stream("KV_swarm-records", "$G", 3, ())
WANTED = {K1: (7, "nats-3"), K2: (11, "nats-2"), K3: (12, "nats-2"), GATE: (2, "nats-1")}


class Reader:
    def __init__(self, server: str) -> None:
        self.server = server

    async def close(self) -> None:
        return None


class Lone:
    """Stands in for the lone servers on the secured copies: says how many were open at once and in which order,
    and hands every reader the list of its own copy, a live connection the list of the stream."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, helds: dict[str, alone.Held]) -> None:
        self.open, self.most, self.opened = set[str](), 0, list[str]()

        @contextmanager
        def opened(copy: Path, binary: str, account: str = "$G") -> Iterator[str]:
            self.open.add(copy.name)
            self.opened.append(copy.name)
            self.most = max(self.most, len(self.open))
            try:
                yield copy.name
            finally:
                self.open.discard(copy.name)

        async def to_copy(url: str) -> Client:
            return cast(Client, Reader(url))

        async def held(client: Client, name: str, said: object = None) -> alone.Held:
            return helds[getattr(client, "server", "live")]

        monkeypatch.setattr(alone, "opened", opened)
        monkeypatch.setattr(alone, "held", held)
        monkeypatch.setattr(service, "to_copy", to_copy)


def copies(tmp_path: Path) -> dict[str, Path]:
    return {server: tmp_path / server for server in SERVERS}


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_the_keeper_reads_the_copies_one_after_the_other_and_keeps_the_newest_record_of_every_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helds = {
        "nats-1": alone.Held(1, 9, {K1: 4, K2: 9, GATE: 2}, 3),
        "nats-2": alone.Held(1, 12, {K1: 4, K2: 11, K3: 12, GATE: 2}, 4),
        "nats-3": alone.Held(3, 7, {K1: 7}, 1),
    }
    lone = Lone(monkeypatch, helds)

    async def at(client: Client, name: str, sequence: int) -> mend.Record:
        return mend.Record(GATE, {}, f"the gate of {cast(Reader, client).server} at {sequence}".encode())

    monkeypatch.setattr(mend, "at", at)
    keeper, outcome = Keeper(settings(tmp_path)), service.Outcome(RECORDS.name, "20261227T210000Z")

    wanted, gate = asyncio.run(keeper.read(RECORDS, copies(tmp_path), outcome))

    assert wanted == WANTED
    assert gate == mend.Record(GATE, {}, b"the gate of nats-1 at 2")
    assert (lone.most, lone.opened) == (1, ["nats-1", "nats-2", "nats-3"])
    assert outcome.copies == {
        "nats-1": {"first": 1, "last": 9, "subjects": 3, "messages": 3},
        "nats-2": {"first": 1, "last": 12, "subjects": 4, "messages": 4},
        "nats-3": {"first": 3, "last": 7, "subjects": 1, "messages": 1},
    }

    other = watch.Stream("KV_kept", "$G", 3, ())
    assert asyncio.run(keeper.read(other, copies(tmp_path), service.Outcome(other.name, "20261227T210000Z")))[1] is None


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_the_keeper_writes_back_from_one_open_copy_at_a_time_and_only_from_the_copies_that_hold_what_is_lacking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lone = Lone(monkeypatch, {"live": alone.Held(1, 9, {K1: 4, K2: 9, GATE: 30}, 3)})
    wrote = list[tuple[list[str], list[str], int]]()

    async def write_back(
        live: Client, readers: dict[str, Client], name: str, lack: dict[str, tuple[int, str, int]]
    ) -> mend.Mended:
        wrote.append((sorted(readers), sorted(lack), len(lone.open)))
        ended = {K3} if K3 in lack else set[str]()
        return mend.Mended({subject: ("digest", 20) for subject in lack if subject != K3}, ["raced"], {K1}, ended)

    async def missing(*asked: object) -> list[str]:
        return []

    monkeypatch.setattr(mend, "write_back", write_back)
    monkeypatch.setattr(mend, "missing", missing)
    keeper = Keeper(settings(tmp_path))

    done = asyncio.run(keeper.written_back(cast(Client, Answers()), RECORDS, copies(tmp_path), WANTED, mend.Floor(9)))

    assert wrote == [(["nats-2"], [K3, K2], 1), (["nats-3"], [K1], 1)]
    assert (lone.most, lone.opened) == (1, ["nats-2", "nats-3"])
    assert (sorted(done.written), done.raced, done.lapsing, done.ended) == ([K1, K2], ["raced", "raced"], {K1}, {K3})


def test_servers_that_refuse_while_records_are_written_back_are_asked_again_and_a_missing_record_stops_the_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lone = Lone(monkeypatch, {"live": alone.Held(1, 9, {}, 0)})
    keeper, asked, lost = Keeper(settings(tmp_path)), list[int](), list[str]()
    kept, wanted = watch.Stream("KV_kept", "$G", 3, ()), {"$KV.kept.a": (5, "nats-1")}

    async def write_back(live: Client, readers: dict[str, Client], stream: str, lack: object) -> mend.Mended:
        asked.append(len(asked))
        if len(asked) < 3:
            raise mend.Refused("STREAM.MSG.GET.KV_kept: TimeoutError")
        return mend.Mended()

    async def missing(*given: object) -> list[str]:
        return lost

    monkeypatch.setattr(mend, "write_back", write_back)
    monkeypatch.setattr(mend, "missing", missing)
    monkeypatch.setattr(service, "MEND_PAUSE_S", 0.0)
    again = keeper.written_back(cast(Client, Answers()), kept, copies(tmp_path), wanted, mend.Floor(9))

    assert asyncio.run(again) == mend.Mended() and asked == [0, 1, 2]
    assert journal(tmp_path) == [("KV_kept", "mending again")] * 2
    assert (lone.most, lone.opened) == (1, ["nats-1"] * 3)
    lost.append("$KV.kept.a")
    with pytest.raises(service.CannotFinish, match="1 records of the copies are not in the stream"):
        asyncio.run(keeper.written_back(cast(Client, Answers()), kept, copies(tmp_path), wanted, mend.Floor(9)))


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_list_of_the_stream_that_stayed_short_is_read_again_by_the_write_back_as_after_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Lone(monkeypatch, {"live": alone.Held(1, 9, {"$KV.kept.a": 5}, 1)})
    keeper, lists, whole = Keeper(settings(tmp_path)), list[int](), alone.held
    kept, wanted = watch.Stream("KV_kept", "$G", 3, ()), {"$KV.kept.a": (5, "nats-1")}

    async def held(client: Client, name: str, said: object = None) -> alone.Held:
        lists.append(len(lists))
        if len(lists) == 1:
            raise alone.Short("the list of KV_kept ends at record 3 and the stream holds record 4")
        return await whole(client, name)

    monkeypatch.setattr(alone, "held", held)
    monkeypatch.setattr(service, "MEND_PAUSE_S", 0.0)

    done = asyncio.run(keeper.written_back(cast(Client, Answers()), kept, copies(tmp_path), wanted, mend.Floor(9)))

    assert done == mend.Mended() and lists == [0, 1, 2]
    assert journal(tmp_path) == [("KV_kept", "mending again")]


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_lone_server_that_does_not_start_is_started_again_by_the_write_back_as_after_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lone = Lone(monkeypatch, {"live": alone.Held(1, 9, {}, 0)})
    keeper, starts, opened = Keeper(settings(tmp_path)), list[int](), alone.opened
    kept, wanted = watch.Stream("KV_kept", "$G", 3, ()), {"$KV.kept.a": (5, "nats-1")}

    @contextmanager
    def late(copy: Path, binary: str, account: str = "$G") -> Iterator[str]:
        starts.append(len(starts))
        if len(starts) == 1:
            raise alone.NotACopy(f"the lone server on {copy} did not listen")
        with opened(copy, binary, account) as url:
            yield url

    async def write_back(live: Client, readers: dict[str, Client], stream: str, lack: object) -> mend.Mended:
        return mend.Mended()

    async def missing(*given: object) -> list[str]:
        return []

    monkeypatch.setattr(alone, "opened", late)
    monkeypatch.setattr(mend, "write_back", write_back)
    monkeypatch.setattr(mend, "missing", missing)
    monkeypatch.setattr(service, "MEND_PAUSE_S", 0.0)

    done = asyncio.run(keeper.written_back(cast(Client, Answers()), kept, copies(tmp_path), wanted, mend.Floor(9)))

    assert done == mend.Mended() and starts == [0, 1]
    assert journal(tmp_path) == [("KV_kept", "mending again")]
    assert (lone.most, lone.opened) == (1, ["nats-1"])


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_list_read_again_during_a_repair_is_a_line_of_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Lone(monkeypatch, {})
    keeper = Keeper(settings(tmp_path))
    kept, wanted = watch.Stream("KV_kept", "$G", 3, ()), {"$KV.kept.a": (5, "nats-1")}

    async def held(client: Client, name: str, said: lead.Told | None = None) -> alone.Held:
        if said is not None:
            said(alone.AGAIN, {"ends": 3, "holds": 4})
        return alone.Held(1, 9, {"$KV.kept.a": 5}, 1)

    monkeypatch.setattr(alone, "held", held)

    asyncio.run(keeper.written_back(cast(Client, Answers()), kept, copies(tmp_path), wanted, mend.Floor(9)))
    asyncio.run(keeper.read(kept, {"nats-1": tmp_path / "nats-1"}, service.Outcome("KV_kept", "20261228T040000Z")))

    assert journal(tmp_path) == [("KV_kept", alone.AGAIN)] * 3
    assert [(line["ends"], line["holds"]) for line in lines(tmp_path)] == [(3, 4)] * 3


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_stream_of_one_record_a_key_too_large_for_the_keepers_memory_is_told_once_with_an_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = service.ROOM_BASE + 1000 * service.ROOM_PER_KEY

    def holding(name: str, keys: int, history: bool = False) -> watch.Stream:
        held = tuple(watch.Copy(server, keys - number, 1, 5000) for number, server in enumerate(SERVERS))
        return replace(stream(name, leader="nats-1"), copies=held, history=history)

    seen = view(holding("KV_swarm-records", 1001), holding("KV_fits", 1000), holding("KV_long", 9000, history=True))
    keeper = Keeper(replace(settings(tmp_path), look_only=True, memory=room))
    looks(monkeypatch, seen, seen, seen)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert journal(tmp_path) == [("KV_swarm-records", service.TOO_LARGE)]
    told = lines(tmp_path)[0]
    assert (told["keys"], told["needs"], told["room"], told["alert"]) == (1001, room + service.ROOM_PER_KEY, room, True)


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_keeper_that_does_not_know_its_memory_says_nothing_of_a_large_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = tuple(watch.Copy(server, 10**9, 1, 10**9) for server in SERVERS)
    seen = view(replace(stream("KV_swarm-records", leader="nats-1"), copies=held))
    keeper = Keeper(replace(settings(tmp_path), look_only=True, memory=0))
    looks(monkeypatch, seen, seen)

    for now in (0.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert not (tmp_path / "rescue" / "journal.jsonl").exists()


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_kept_stream_with_no_copy_in_sight_needs_no_memory_and_is_never_told_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unseen = replace(stream("KV_swarm-records", leader="nats-1"), copies=())
    keeper = Keeper(replace(settings(tmp_path), look_only=True, memory=service.ROOM_BASE - 1))
    looks(monkeypatch, view(unseen), view(unseen))

    for now in (0.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert service.needs(unseen) == (0, 0) and not keeper.outgrows(unseen)
    assert journal(tmp_path) == [("KV_swarm-records", service.UNSEEN)]


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_stream_with_a_history_too_large_for_the_memory_of_a_keeper_that_mends_it_is_told_by_its_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = service.ROOM_BASE + 1000 * service.ROOM_PER_RECORD

    def holding(name: str, records: int) -> watch.Stream:
        held = tuple(watch.Copy(server, records - number, 1, 5000) for number, server in enumerate(SERVERS))
        return replace(stream(name, leader="nats-1"), copies=held, history=True)

    long, fits = holding("KV_long", 1001), holding("KV_short", 1000)
    mending = Keeper(replace(settings(tmp_path), look_only=True, mends_history=True, memory=room))
    looks(monkeypatch, view(long, fits), view(long, fits))

    for now in (0.0, 8.0):
        asyncio.run(mending.tick(cast(Client, Answers()), now))

    assert journal(tmp_path) == [("KV_long", service.TOO_LARGE)]
    told = lines(tmp_path)[0]
    assert (told["keys"], told["needs"], told["room"]) == (1001, room + service.ROOM_PER_RECORD, room)
    assert mending.outgrows(long) and not mending.outgrows(fits)
    assert Keeper(replace(mending.settings, mends_history=False)).too_large(view(long, fits)) == {}


@pytest.mark.feature("keeper-starts-no-repair-it-can-not-hold")
def test_a_stream_with_a_history_too_large_for_the_keepers_memory_is_refused_and_no_repair_of_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = service.ROOM_BASE + 1000 * service.ROOM_PER_RECORD
    held = tuple(watch.Copy(server, 1001, 1, 5000) for server in SERVERS)
    long = replace(stream("KV_long"), copies=held, history=True)
    keeper, begun = Keeper(replace(settings(tmp_path), mends_history=True, memory=room)), list[str]()

    async def repair(client: Client, one: watch.Stream) -> service.Outcome:
        begun.append(one.name)
        return service.Outcome(one.name, "mended")

    monkeypatch.setattr(keeper, "repair", repair)

    for _ in range(2):
        assert asyncio.run(keeper.tried(cast(Client, Answers()), long)) is None

    assert begun == [] and journal(tmp_path) == [("KV_long", "refused")]
    assert (lines(tmp_path)[0]["why"], lines(tmp_path)[0]["alert"]) == (service.TOO_LARGE, True)


@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_the_keeper_reads_the_memory_it_may_hold_from_its_control_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = tmp_path / "memory.max"
    said.write_text("1073741824\n")
    assert service.room(said) == 1 << 30

    said.write_text("max\n")
    assert service.room(said) == 0
    assert service.room(tmp_path / "none") == 0

    assert settings(tmp_path).memory == 0
    held = json.loads((tmp_path / "settings.json").read_text())
    (tmp_path / "bare.json").write_text(json.dumps({key: value for key, value in held.items() if key != "memory"}))
    monkeypatch.setattr(service, "room", lambda: 1 << 20)
    assert service.Settings.load(tmp_path / "bare.json").memory == 1 << 20


@pytest.mark.feature("keeper-starts-no-repair-it-can-not-hold")
def test_a_stream_too_large_for_the_keepers_memory_is_refused_and_no_repair_of_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repair that outgrows the keeper's memory ends in the middle of its writes, with the gate held."""
    room = service.ROOM_BASE + 1000 * service.ROOM_PER_KEY
    large = replace(stream("KV_swarm-records"), copies=tuple(watch.Copy(server, 1001, 1, 5000) for server in SERVERS))
    fits = replace(stream("KV_fits"), copies=tuple(watch.Copy(server, 1000, 1, 5000) for server in SERVERS))
    keeper, begun = Keeper(replace(settings(tmp_path), memory=room)), list[str]()

    async def repair(client: Client, one: watch.Stream) -> service.Outcome:
        begun.append(one.name)
        (keeper.settings.rescue / one.name).mkdir(parents=True, exist_ok=True)
        return service.Outcome(one.name, "mended")

    monkeypatch.setattr(keeper, "repair", repair)

    for _ in range(2):
        assert asyncio.run(keeper.tried(cast(Client, Answers()), large)) is None
    assert asyncio.run(keeper.tried(cast(Client, Answers()), fits)) == service.Outcome("KV_fits", "mended")

    assert begun == ["KV_fits"] and journal(tmp_path) == [("KV_swarm-records", "refused")]
    assert (lines(tmp_path)[0]["why"], lines(tmp_path)[0]["alert"]) == (service.TOO_LARGE, True)


@pytest.mark.feature("keeper-starts-no-repair-it-can-not-hold")
def test_a_look_only_keeper_says_it_would_refuse_a_due_stream_too_large_for_its_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = service.ROOM_BASE + 1000 * service.ROOM_PER_KEY
    large = replace(stream("KV_swarm-records"), copies=tuple(watch.Copy(server, 1001, 1, 5000) for server in SERVERS))
    keeper, seen = Keeper(replace(settings(tmp_path), look_only=True, memory=room)), view(large)
    looks(monkeypatch, seen, seen, seen)

    for now in (0.0, 3.0, 8.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    would = [line for line in lines(tmp_path) if line["step"] == "would refuse"]
    assert [(line["stream"], line["why"], line["alert"]) for line in would] == [
        ("KV_swarm-records", service.TOO_LARGE, True)
    ]
    assert "would repair" not in [step for _, step in journal(tmp_path)]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_the_first_list_of_a_stream_with_a_history_that_stayed_short_is_read_again_as_after_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, lists = Keeper(settings(tmp_path)), list[int]()

    async def rows(client: Client, name: str, said: object = None) -> list[tuple[int, str]]:
        return [(4, "$KV.long.a")]

    async def held(client: Client, name: str, said: object = None) -> alone.Held:
        lists.append(len(lists))
        if len(lists) < 3:
            raise alone.Short("the list of KV_long ends at record 3 and the stream holds record 4")
        return alone.Held(1, 4, {"$KV.long.a": 4}, 1)

    async def counts(client: Client, name: str) -> dict[str, int]:
        return {"$KV.long.a": 1}

    monkeypatch.setattr(alone, "rows", rows)
    monkeypatch.setattr(alone, "held", held)
    monkeypatch.setattr(mend, "counts", counts)
    monkeypatch.setattr(service, "MEND_PAUSE_S", 0.0)
    live = copy = cast(Client, Answers())

    done = asyncio.run(keeper.written_back_history(live, copy, "KV_long", mend.Floor(9), True))

    assert (done.owed, done.written, lists) == (0, 0, [0, 1, 2])
    assert journal(tmp_path) == [("KV_long", "mending again")] * 2


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_only_the_newest_copy_of_a_stream_with_a_history_is_opened_to_write_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helds = {
        "nats-1": alone.Held(1, 9, {K1: 4, K2: 9}, 6),
        "nats-2": alone.Held(1, 12, {K1: 4, K2: 11, K3: 12}, 9),
        "nats-3": alone.Held(3, 12, {K1: 7, K3: 12}, 8),
    }
    lone = Lone(monkeypatch, helds)
    keeper, fed = Keeper(replace(settings(tmp_path), mends_history=True)), list[tuple[str, int]]()
    floors = list[mend.Floor]()

    async def led(client: Client, monitors: object, one: watch.Stream, tell: object = None) -> lead.Led:
        return lead.Led("nats-1", ("nats-2", "nats-3"), True)

    async def hold(client: Client) -> int:
        return 0

    async def fill(client: Client, name: str, upto: int) -> int:
        return 0

    async def written_back_history(
        client: Client, copy: Client, name: str, floor: mend.Floor, kept: bool
    ) -> mend.HistoryMended:
        fed.append((cast(Reader, copy).server, len(lone.open)))
        floors.append(floor)
        return mend.HistoryMended(0, 0, set())

    async def own_log(*asked: object) -> tuple[frozenset[int], frozenset[int]]:
        return frozenset({10}), frozenset({10})

    monkeypatch.setattr(lead, "lead", led)
    monkeypatch.setattr(keeper, "secure", lambda one, folder: copies(tmp_path))
    monkeypatch.setattr(keeper, "hold", hold)
    monkeypatch.setattr(keeper, "fill", fill)
    monkeypatch.setattr(keeper, "written_back_history", written_back_history)
    monkeypatch.setattr(keeper, "tail", own_log)

    outcome = asyncio.run(keeper.repair(cast(Client, Answers()), replace(stream("KV_long"), history=True)))

    assert fed == [("nats-2", 1)] and floors == [mend.Floor(9, 0, frozenset({10}), frozenset({10}))]
    assert (lone.most, lone.opened) == (1, ["nats-1", "nats-2", "nats-3", "nats-2"])
    assert outcome.notes[0] == "newest copy nats-2"


@pytest.mark.feature("keeper-knows-the-end-of-its-leaders-own-log")
def test_records_a_leader_committed_from_its_own_log_once_it_led_are_told_from_writes_after_the_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy that becomes the leader counts the entries it had taken and not yet counted when it was secured."""
    lone = Lone(monkeypatch, {"live": alone.Held(1, 30, {K1: 8, K2: 9, K3: 4, GATE: 30}, 4)})
    cut = datetime(2026, 12, 28, 4, 39, 57, tzinfo=UTC)
    stored_at = {8: cut - timedelta(seconds=2), 9: cut + timedelta(seconds=40)}
    lasts, asked = {"nats-1": 5, "nats-2": 12, "nats-3": 12}, list[tuple[str, int]]()
    spans = list[tuple[str, list[int], int]]()

    async def stored(client: Client, name: str, sequence: int) -> datetime:
        asked.append((getattr(client, "server", "live"), sequence))
        return stored_at[sequence]

    async def ended(client: Client, name: str) -> datetime:
        asked.append((cast(Reader, client).server, 0))
        return cut

    async def apart(client: Client, copy: Client, name: str, span: Iterable[int]) -> frozenset[int]:
        spans.append((cast(Reader, copy).server, list(span), len(lone.open)))
        return frozenset({7, 8, 9} & set(spans[-1][1]))

    monkeypatch.setattr(mend, "stored", stored)
    monkeypatch.setattr(mend, "ended", ended)
    monkeypatch.setattr(mend, "apart", apart)
    monkeypatch.setattr(watch, "clocks", lambda monitors: dict.fromkeys(monitors, 0.2))
    keeper = Keeper(settings(tmp_path))

    own, parted = asyncio.run(keeper.tail(cast(Client, Answers()), RECORDS, copies(tmp_path), lasts, 5))

    assert own == frozenset({8}) and asked == [("nats-2", 0), ("live", 8), ("live", 9)]
    assert (parted, spans) == (frozenset({7, 8}), [("nats-2", [8, 9], 1), ("nats-2", [6, 7], 1)])
    assert (lone.most, lone.opened) == (1, ["nats-2"])
    assert journal(tmp_path) == [(RECORDS.name, "own log")]
    said = lines(tmp_path)[0]
    assert (said["records"], said["above"], said["apart"]) == (1, 2, 2)

    Lone(monkeypatch, {"live": alone.Held(1, 5, {K1: 4, K3: 5}, 2)})
    nothing = asyncio.run(keeper.tail(cast(Client, Answers()), RECORDS, copies(tmp_path), lasts, 5))
    assert nothing == (frozenset(), frozenset()) and len(asked) == 3 and len(spans) == 2


@pytest.mark.feature("keeper-reads-the-clocks-before-it-trusts-an-hour")
def test_a_record_the_newest_copy_holds_at_its_sequence_is_own_log_whatever_hour_it_carries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Lone(monkeypatch, {"live": alone.Held(1, 30, {K1: 8, K2: 9, GATE: 30}, 3)})
    lasts, read = {"nats-1": 5, "nats-2": 12, "nats-3": 12}, list[str]()

    async def apart(client: Client, copy: Client, name: str, span: Iterable[int]) -> frozenset[int]:
        return frozenset()

    async def hour(*asked: object) -> datetime:
        read.append("hour")
        return datetime(2026, 12, 28, tzinfo=UTC)

    def clocks(monitors: object) -> dict[str, float]:
        read.append("clocks")
        return {}

    monkeypatch.setattr(mend, "apart", apart)
    monkeypatch.setattr(mend, "stored", hour)
    monkeypatch.setattr(mend, "ended", hour)
    monkeypatch.setattr(watch, "clocks", clocks)

    found = asyncio.run(Keeper(settings(tmp_path)).tail(cast(Client, Answers()), RECORDS, copies(tmp_path), lasts, 5))

    assert (found, read) == ((frozenset({8, 9}), frozenset()), [])
    assert [step for _, step in journal(tmp_path)] == ["own log"]


@pytest.mark.feature("keeper-reads-the-clocks-before-it-trusts-an-hour")
@pytest.mark.parametrize("ahead", [{"nats-1": 0.1, "nats-2": -130.0, "nats-3": 0.0}, {"nats-1": 0.0, "nats-3": 0.0}])
def test_with_a_server_clock_off_or_unread_a_record_the_newest_copy_does_not_hold_is_left_as_a_later_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ahead: dict[str, float]
) -> None:
    Lone(monkeypatch, {"live": alone.Held(1, 30, {K1: 8, K2: 9, GATE: 30}, 3)})
    lasts, read = {"nats-1": 5, "nats-2": 12, "nats-3": 12}, list[str]()

    async def apart(client: Client, copy: Client, name: str, span: Iterable[int]) -> frozenset[int]:
        return frozenset({9} & set(span))

    async def hour(*asked: object) -> datetime:
        read.append("hour")
        return datetime(2026, 12, 28, tzinfo=UTC)

    monkeypatch.setattr(mend, "apart", apart)
    monkeypatch.setattr(mend, "stored", hour)
    monkeypatch.setattr(mend, "ended", hour)
    monkeypatch.setattr(watch, "clocks", lambda monitors: ahead)
    keeper = Keeper(replace(settings(tmp_path), monitors=dict.fromkeys(lasts, "http://127.0.0.1:9")))

    found = asyncio.run(keeper.tail(cast(Client, Answers()), RECORDS, copies(tmp_path), lasts, 5))

    assert (found, read) == ((frozenset({8}), frozenset()), [])
    said = lines(tmp_path)
    assert [(line["step"], line.get("alert")) for line in said] == [("clocks apart", True), ("own log", None)]
    assert (said[0]["ahead"], said[0]["records"], said[1]["records"]) == (ahead, 1, 1)


@pytest.mark.feature("keeper-knows-where-its-own-log-parts-from-the-newest-copy")
def test_a_stream_with_a_history_is_owed_the_newest_copys_records_where_its_leaders_own_log_parts_from_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, waves = Keeper(settings(tmp_path)), list[list[tuple[int, str]]]()

    async def rows(client: Client, name: str, said: object = None) -> list[tuple[int, str]]:
        return [(1, K1), (2, K1), (3, K2)]

    async def held(client: Client, name: str, said: object = None) -> alone.Held:
        return alone.Held(1, 3, {K1: 3, K2: 2}, 3)

    async def counts(client: Client, name: str) -> dict[str, int]:
        return {K1: 3, K2: 2}

    async def write_wave(*asked: object) -> mend.Written:
        waves.append(list(cast(list[tuple[int, str]], asked[3])))
        return []

    monkeypatch.setattr(alone, "rows", rows)
    monkeypatch.setattr(alone, "held", held)
    monkeypatch.setattr(mend, "counts", counts)
    monkeypatch.setattr(mend, "write_wave", write_wave)
    live = copy = cast(Client, Answers())
    floor = mend.Floor(1, 0, frozenset({2, 3}), frozenset({2, 3}))

    done = asyncio.run(keeper.written_back_history(live, copy, "KV_long", floor, True))

    assert (done.owed, done.raced, waves) == (2, set(), [[(2, K1), (3, K2)]])


def test_a_gate_that_can_not_be_read_from_its_copy_ends_the_repair_before_it_has_begun_and_it_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until the first copy is taken out nothing of the servers has changed, and the gate is read before that."""
    Lone(monkeypatch, {server: alone.Held(1, 9, {GATE: 2, K1: 9}, 2) for server in SERVERS})
    keeper, led = Keeper(settings(tmp_path)), list[str]()

    async def at(client: Client, name: str, sequence: int) -> mend.Record:
        raise mend.Refused("STREAM.MSG.GET.KV_swarm-records: TimeoutError")

    async def taken_out(client: Client, monitors: object, one: watch.Stream, tell: object = None) -> lead.Led:
        led.append(one.name)
        return lead.Led("nats-1", (), True)

    monkeypatch.setattr(mend, "at", at)
    monkeypatch.setattr(lead, "lead", taken_out)
    monkeypatch.setattr(keeper, "secure", lambda one, folder: copies(tmp_path))

    for _ in range(2):
        assert asyncio.run(keeper.tried(cast(Client, Answers()), stream(RECORDS.name))) is None

    assert led == [] and not keeper.stopped(RECORDS.name) and not keeper.halted()
    assert [step for _, step in journal(tmp_path)] == ["seen", "secured", "not begun", "seen", "secured"]
