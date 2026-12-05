"""One handoff transfers pass over every kind of transfer row: the binding each row gets, the seat occupancy and transfer
list it reads in bulk, and the round trips it makes for rows whose binding does not change."""

import json
from collections.abc import Iterable, Iterator
from dataclasses import asdict, replace
from itertools import count
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.inbox.seats import Occupancy
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError

pytestmark = pytest.mark.unit
DOC = "# Handoff v2\n## Next\nCheck the saved proof and verify it passed.\n## Read first\nNone\n"
HIVE = {"runtime_target": {"host_id": "hive-b"}, "generation": 3}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "workstation")
    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig("sw", "/repo", 1, 0))
    return found


def _handed(store: RedisStore, kind: str, **successor: Any) -> dict[str, Any]:
    """A transfer from the finished agent of seat ``kind`` to a successor seated after it and attached to it."""
    old = AgentRecord(f"sw-old-{kind}", "eng", f"t-{kind}", seat=f"eng-{kind}@sw", state="finished")
    store.seats.occupy(old.seat, old.name, 1)
    row = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, **{"name": f"sw-new-{kind}", "state": "working", "launched_at": 40, **successor})
    if new.execution_id:
        store.redis.hset(store.key("sw", "executions"), new.execution_id, json.dumps(asdict(new)))
        store.redis.hset(store.key("sw", "agents"), new.name, json.dumps(asdict(new)))
    else:
        store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 2)
    transfers.attach(store, "sw", new)
    return row


def _report(store: RedisStore, names: list[str], executions: dict[str, str]) -> None:
    from scripts.hive import reports

    found = {execution: {"name": name, "generation": 3} for execution, name in executions.items()}
    store.redis.set(reports.key("hive-b"), json.dumps({"names": names, "panes": {}, "executions": found}))


def _bindings(store: RedisStore) -> dict[str, dict[str, Any]]:
    return {row["id"]: row["binding"] for row in transfers.list_transfers(store, "sw")}


def _counted(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every round trip the store's client makes from now on: a command, or one pipeline execution."""
    from redis.client import Pipeline

    trips: list[tuple[Any, ...]] = []
    direct = store.redis.execute_command
    batched, immediate = Pipeline.execute, Pipeline.immediate_execute_command

    def command(*args: Any, **kwargs: Any) -> Any:
        trips.append(args[:2])
        return direct(*args, **kwargs)

    def pipeline(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        trips.append(("PIPELINE",))
        return batched(pipe, *args, **kwargs)

    def watched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        trips.append(args[:2])
        return immediate(pipe, *args, **kwargs)

    monkeypatch.setattr(store.redis, "execute_command", command)
    monkeypatch.setattr(Pipeline, "execute", pipeline)
    monkeypatch.setattr(Pipeline, "immediate_execute_command", watched)
    return trips


@pytest.mark.feature("swarm-handoff-binding")
def test_one_pass_gives_each_kind_of_transfer_row_the_binding_it_gets_today(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "now_ms", lambda: 500)
    live = _handed(store, "live")
    hive = _handed(store, "hive", execution_id="x-hive", **HIVE)
    gone = _handed(store, "gone")
    unlisted = _handed(store, "unlisted", execution_id="x-unlisted", **HIVE)
    _report(store, ["sw-new-hive"], {"x-hive": "sw-new-hive", "x-unlisted": "sw-new-unlisted"})
    failed = _handed(store, "failed")
    transfers.failed(store, "sw", AgentRecord("sw-new-failed", "eng", "t-failed"), "herdr refused the pane")
    superseded = _handed(store, "superseded")
    store.seats.occupy("eng-superseded@sw", "sw-third", 3)
    stale = _handed(store, "stale")
    store.seats.occupy("eng-stale@sw", "sw-new-stale", 3)
    unlaunched = _handed(store, "unlaunched", state="starting")
    unsuccessored = transfers.record(
        store, "sw", AgentRecord("sw-old-none", "eng", "t-none", seat="eng-none@sw"), "recycle", DOC, 30
    )
    kept = _handed(store, "kept")
    row = transfers.get(store, "sw", kept["id"])
    row["binding"] = {"state": "live", "at": 77, "session": "sw-new-kept"}
    store.redis.hset(store.key("sw", "transfers"), kept["id"], json.dumps(row))
    retry = next(row for row in transfers.list_transfers(store, "sw") if row.get("retry_of") == failed["id"])

    transfers.observe(store, "sw", {"sw-new-live"})

    assert _bindings(store) == {
        live["id"]: {"state": "live", "at": 500, "session": "sw-new-live"},
        hive["id"]: {"state": "live", "at": 500, "session": "sw-new-hive"},
        gone["id"]: {"state": "absent", "at": 500, "session": "sw-new-gone"},
        unlisted["id"]: {"state": "absent", "at": 500, "session": "sw-new-unlisted"},
        failed["id"]: {"state": "absent", "at": 500, "session": "sw-new-failed"},
        retry["id"]: {"state": "pending"},
        superseded["id"]: {"state": "pending"},
        stale["id"]: {"state": "pending"},
        unlaunched["id"]: {"state": "pending"},
        unsuccessored["id"]: {"state": "pending"},
        kept["id"]: {"state": "live", "at": 77, "session": "sw-new-kept"},
    }


@pytest.mark.feature("swarm-handoff-binding")
def test_the_bulk_seat_read_gives_each_seat_what_its_single_read_gives(store: RedisStore) -> None:
    store.seats.occupy("eng-1@sw", "sw-a", 1)
    store.seats.occupy("eng-1@sw", "sw-b", 2)
    store.seats.occupy("eng-2@sw", "sw-c", 1)
    seats = ["eng-1@sw", "eng-2@sw", "eng-9@sw", "eng-1@sw"]

    assert store.seats.occupants(seats) == {seat: store.seats.occupant(seat) for seat in seats}
    assert store.seats.occupants([]) == {}


@pytest.mark.feature("swarm-handoff-binding")
def test_the_scanned_transfer_list_equals_the_single_read_past_one_scan_page(store: RedisStore) -> None:
    from scripts.swarm import hash_pages

    rows = [{"id": f"{number:04x}", "at": number % 7, "task": "t1"} for number in range(hash_pages.PAGE * 2 + 50)]
    store.redis.hset(store.key("sw", "transfers"), mapping={row["id"]: json.dumps(row) for row in rows})
    ordered = sorted(rows, key=lambda row: (row["at"], row["id"]))

    assert transfers.scan_transfers(store, "sw") == ordered
    assert transfers.list_transfers(store, "sw") == ordered


@pytest.mark.feature("swarm-handoff-binding")
@pytest.mark.parametrize("taker", ["sw-other", "sw-new-taken"])
def test_a_seat_taken_after_the_pass_read_it_leaves_its_transfer_unbound(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, taker: str
) -> None:
    row = _handed(store, "taken")
    read = store.seats.occupants

    def then_taken(addresses: Iterable[str]) -> dict[str, Occupancy]:
        found = read(addresses)
        store.seats.occupy("eng-taken@sw", taker, 3)
        return found

    monkeypatch.setattr(store.seats, "occupants", then_taken)
    transfers.observe(store, "sw", {"sw-new-taken"})

    assert transfers.get(store, "sw", row["id"])["binding"] == {"state": "pending"}


@pytest.mark.feature("swarm-handoff-binding")
def test_a_seat_taken_while_its_binding_is_written_refuses_the_write(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _handed(store, "racing")
    watch = store.seats.watch

    def then_taken(pipe: Any, address: str) -> Occupancy:
        held = watch(pipe, address)
        store.redis.hset(store.seats.key(address), mapping={"occupant": "sw-other", "generation": 3})
        return held

    monkeypatch.setattr(store.seats, "watch", then_taken)
    with pytest.raises(SwarmError, match=r"^The transfer changed; retry the command$"):
        transfers.observe(store, "sw", {"sw-new-racing"})

    assert transfers.get(store, "sw", row["id"])["binding"] == {"state": "pending"}


def _quiet_rows(store: RedisStore, numbers: range) -> None:
    """Rows a pass leaves as they are once settled: local and hive successors gone absent, superseded seats, and seats
    their successor holds at a later generation than it attached at."""
    for number in numbers:
        _handed(store, f"local{number}")
        _handed(store, f"hive{number}", execution_id=f"x{number}", **HIVE)
        _handed(store, f"superseded{number}")
        store.seats.occupy(f"eng-superseded{number}@sw", f"sw-third{number}", 3)
        _handed(store, f"stale{number}")
        store.seats.occupy(f"eng-stale{number}@sw", f"sw-new-stale{number}", 3)


def _settled_pass_trips(store: RedisStore, trips: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """The round trips of one pass over rows a first pass already settled, which must leave every binding as it is."""
    transfers.observe(store, "sw", set())
    before, start = _bindings(store), len(trips)
    transfers.observe(store, "sw", set())
    made = trips[start:]
    assert _bindings(store) == before
    return made


def _scans(trips: list[tuple[Any, ...]]) -> int:
    return sum(1 for trip in trips if trip[0] == "HSCAN")


@pytest.mark.feature("swarm-handoff-hive-binding")
def test_unchanged_rows_add_no_round_trips_and_the_hash_adds_one_per_scan_page(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import hash_pages

    clock: Iterator[int] = count(1000, 1000)
    monkeypatch.setattr(transfers, "now_ms", lambda: next(clock))
    _report(store, [], {})
    _quiet_rows(store, range(2))
    trips = _counted(store, monkeypatch)
    few = _settled_pass_trips(store, trips)
    _quiet_rows(store, range(2, 14))
    many = _settled_pass_trips(store, trips)
    filler = [
        {"id": f"f{number:04x}", "at": 1, "task": "t-filler", "successor": "", "binding": {"state": "pending"}}
        for number in range(hash_pages.PAGE * 2)
    ]
    store.redis.hset(store.key("sw", "transfers"), mapping={row["id"]: json.dumps(row) for row in filler})
    paged = _settled_pass_trips(store, trips)

    assert ("PIPELINE",) in few
    assert ("HSCAN", store.key("sw", "transfers")) in few
    assert ("HGETALL", store.key("sw", "transfers")) not in few + many + paged
    assert many == few
    assert [trip for trip in paged if trip[0] != "HSCAN"] == [trip for trip in few if trip[0] != "HSCAN"]
    assert _scans(paged) >= _scans(few) + 2


@pytest.mark.feature("swarm-handoff-binding")
def test_an_absent_binding_that_stays_absent_keeps_its_first_stamp(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock: Iterator[int] = count(1000, 1000)
    monkeypatch.setattr(transfers, "now_ms", lambda: next(clock))
    row = _handed(store, "gone")
    transfers.observe(store, "sw", set())
    first = transfers.get(store, "sw", row["id"])["binding"]
    transfers.observe(store, "sw", set())

    assert first["state"] == "absent"
    assert transfers.get(store, "sw", row["id"])["binding"] == first


@pytest.mark.feature("swarm-handoff-binding")
def test_a_confirmation_written_after_the_pass_read_its_row_survives_the_binding_write(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _handed(store, "confirmed")
    successor = AgentRecord("sw-new-confirmed", "eng", "t-confirmed", seat="eng-confirmed@sw")
    read = store.seats.occupants

    def then_confirmed(addresses: Iterable[str]) -> dict[str, Occupancy]:
        found = read(addresses)
        transfers.confirm(store, "sw", row["id"], successor, transfers.first_next(DOC), 90)
        return found

    monkeypatch.setattr(store.seats, "occupants", then_confirmed)
    transfers.observe(store, "sw", {"sw-new-confirmed"})
    written = transfers.get(store, "sw", row["id"])

    assert written["continuity"]["state"] == "confirmed"
    assert written["binding"]["state"] == "live"
