import json
from typing import Any

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> Any:
    import fakeredis

    from scripts.swarm.store import RedisStore

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    from scripts.swarm import fencing, lease

    at = [1000]
    monkeypatch.setattr(fencing, "now_ms", lambda: at[0])
    monkeypatch.setattr(lease, "now_ms", lambda saved: at[0])
    return at


def _row(execution_id: str, name: str, generation: int, **extra: Any) -> dict[str, Any]:
    return {"execution_id": execution_id, "name": name, "seat": "eng-1", "generation": generation, **extra}


def _migrated(store: Any) -> Any:
    from scripts.swarm import fencing

    fencing.migrate_records(store, "sw", writers_upgraded=True)
    return fencing.records(store, "sw")


def _document(store: Any) -> Any:
    from scripts.events.redis_state import RedisStateStore
    from scripts.swarm import fencing

    return RedisStateStore(store.redis, fencing.BUCKET).get("sw")


def _document_key(store: Any) -> str:
    from scripts.events.redis_state import RedisStateStore
    from scripts.swarm import fencing

    return RedisStateStore(store.redis, fencing.BUCKET).watch_key


def _log(store: Any) -> list[dict[str, str]]:
    from scripts.tick.adapters.records_redis import RedisRecords

    return [fields for _, fields in store.redis.xrange(RedisRecords(store.redis).log_key("sw"))]


def test_every_record_of_a_swarm_shares_its_hash_tag(store: Any) -> None:
    from scripts.swarm.store import PREFIX
    from scripts.tick.adapters.records_redis import RedisRecords

    port = RedisRecords(store.redis, "root")
    assert port.key("sw", "executions") == "root:{sw}:fence:executions"
    assert port.revision_key("sw") == "root:{sw}:fence:revision"
    assert port.log_key("sw") == "root:{sw}:fence:log"
    assert RedisRecords(store.redis).key("sw", "meta") == f"{PREFIX}:{{sw}}:fence:meta"


def test_both_layouts_answer_the_records_port(store: Any) -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import Records

    whole = fencing.records(store, "sw")
    assert isinstance(whole, fencing.WholeDocumentRecords)
    assert whole.layout("sw") == fencing.DOCUMENT
    assert whole.sections("sw", ("meta",))["meta"]["epoch"].value == 0
    port = _migrated(store)
    assert isinstance(port, Records)
    assert port.layout("sw") == fencing.RECORDS


def test_migration_copies_the_document_into_records_and_reads_it_back(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease

    held = lease.acquire(store, "sw", "home")
    assert held is not None
    fencing.write(store, "sw", lambda doc: doc["executions"].update(a=_row("a", "eng", 1)))
    fencing.write(store, "sw", lambda doc: doc["archive"].update(z=_row("z", "old", 0)))
    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"agent": "eng"}))
    before = fencing.read(store, "sw")

    written = fencing.migrate_records(store, "sw", writers_upgraded=True)

    after = fencing.read(store, "sw")
    assert written == 11
    assert after[fencing.RECORDS_SLUG] == "sw"
    indexed = fencing.records(store, "sw").record("sw", fencing.ARCHIVED_NAMES, "old")
    assert indexed is not None and indexed.value == "z"
    skipped = ("archive_ref", fencing.RECORDS_SLUG)
    assert {key: value for key, value in after.items() if key not in skipped} == {
        key: value for key, value in before.items() if key not in skipped
    }
    assert fencing.migrate_records(store, "sw", writers_upgraded=True) == 0


def test_migration_waits_for_every_writer_and_the_redis_backend(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import state
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError

    with pytest.raises(
        SwarmError, match="^upgrade every live fencing reader and writer before migrating to per record keys$"
    ):
        fencing.migrate_records(store, "sw")
    monkeypatch.setenv(state.BACKEND_ENV, "bus")
    with pytest.raises(SwarmError, match="^per record fencing keys need the Redis state backend$"):
        fencing.migrate_records(store, "sw", writers_upgraded=True)
    assert fencing.records(store, "sw").layout("sw") == fencing.DOCUMENT


def test_migration_retries_when_the_document_changes_under_it(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing

    real = fencing.hydrate_archive
    calls: list[int] = []

    def racing(saved: Any, doc: dict[str, Any]) -> None:
        real(saved, doc)
        if not calls:
            fencing.write(store, "sw", lambda raced: raced.update(epoch=7))
        calls.append(1)

    fencing.read(store, "sw")
    monkeypatch.setattr(fencing, "hydrate_archive", racing)
    fencing.migrate_records(store, "sw", writers_upgraded=True)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["epoch"] == 7


def test_a_pass_on_records_writes_no_whole_document(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease

    held = lease.acquire(store, "sw", "home")
    assert held is not None
    _migrated(store)
    document = _document(store)

    lease.fenced(store, "sw", held, lambda doc: doc["executions"].update(a=_row("a", "eng", 1)))
    lease.fenced(store, "sw", held.epoch, lambda doc: doc["intents"].update(i={"epoch": held.epoch}))
    lease.fenced(
        store, "sw", held, lambda doc: doc["executions"].update(old=_row("old", "gone", 0), new=_row("new", "gone", 1))
    )
    with lease.fencing(held.epoch):
        assert store.execution_registry.archive("sw") == 1
    assert fencing.authority_held(store, "sw", "none") is False
    clock[0] += lease.ttl_ms() - lease.tick_ms()
    renewed = lease.renew(store, "sw", held)

    assert _document(store) == document
    assert set(fencing.read(store, "sw")["archive"]) == {"old"}
    assert fencing.execution_row(store, fencing.read(store, "sw"), "old") == _row("old", "gone", 0)
    current = {"a": _row("a", "eng", 1), "new": _row("new", "gone", 1)}
    assert fencing.read(store, "sw")["executions"] == current
    assert fencing.read(store, "sw")["intents"] == {"i": {"epoch": held.epoch}}
    assert lease.current(store, "sw") == renewed
    port = fencing._port(store)
    assert store.redis.hget(port.key("sw", "touched"), "sw:records") == store.redis.get(port.revision_key("sw"))
    assert store.redis.hget(_document_key(store), "sw:records") is None
    assert fencing.read_executions(store, "sw") == current


def test_a_stale_controller_racing_a_takeover_is_refused_at_the_write(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease
    from scripts.swarm.store import SwarmError

    first = lease.acquire(store, "sw", "home")
    assert first is not None
    _migrated(store)
    clock[0] = first.expires_at - 1
    taken: list[Any] = []

    def stale(doc: dict[str, Any]) -> None:
        doc["executions"]["stale"] = _row("stale", "eng", 1)
        clock[0] = first.expires_at
        taken.append(lease.acquire(store, "sw", "other"))

    with pytest.raises(SwarmError, match="the controller lease is stale"):
        lease.fenced(store, "sw", first, stale)

    second = taken[0]
    assert len(taken) == 1
    assert second is not None and second.owner == "other" and second.epoch == first.epoch + 1
    assert lease.current(store, "sw") == second
    assert "stale" not in fencing.read(store, "sw")["executions"]
    lease.fenced(store, "sw", second, lambda doc: doc["executions"].update(live=_row("live", "eng", 2)))
    assert set(fencing.read(store, "sw")["executions"]) == {"live"}
    assert [entry["owner"] for entry in _log(store)][-1] == "other"


def test_two_writers_on_different_records_both_commit(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    inner: list[int] = []

    def outer(doc: dict[str, Any]) -> None:
        if not inner:
            inner.append(1)
            fencing.write(store, "sw", lambda other: other["grants"].update(g={"n": 1}))
        doc["registrations"]["r"] = {"n": 2}

    fencing.write(store, "sw", outer)
    doc = fencing.read(store, "sw")
    assert doc["grants"] == {"g": {"n": 1}}
    assert doc["registrations"] == {"r": {"n": 2}}
    assert inner == [1]


def test_two_writers_on_one_record_retry_the_second(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    calls: list[int] = []

    def outer(doc: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            fencing.write(store, "sw", lambda other: other["grants"].update(g={"n": 1}))
        doc["grants"]["g"] = {"n": doc["grants"].get("g", {}).get("n", 0) + 10}

    fencing.write(store, "sw", outer)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["grants"] == {"g": {"n": 11}}


def test_a_write_that_keeps_conflicting_gives_up(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError

    _migrated(store)
    monkeypatch.setattr(fencing, "ATTEMPTS", 2)

    def outer(doc: dict[str, Any]) -> None:
        fencing.write(store, "sw", lambda other: other.update(epoch=other["epoch"] + 1))
        doc["epoch"] = 100

    with pytest.raises(SwarmError, match="kept changing"):
        fencing.write(store, "sw", outer)


def test_an_unchanged_write_sends_no_batch_and_returns_its_result(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    revision = store.redis.get(fencing.RedisRecords(store.redis).revision_key("sw"))
    assert fencing.write(store, "sw", lambda doc: "same") == "same"
    assert store.redis.get(fencing.RedisRecords(store.redis).revision_key("sw")) == revision


def test_the_name_index_follows_the_newest_execution(store: Any) -> None:
    from scripts.swarm import fencing

    port = _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["executions"].update(a=_row("a", "eng", 1), b=_row("b", "eng", 2)))
    assert port.record("sw", fencing.BY_NAME, "eng").value == "b"
    fencing.write(store, "sw", lambda doc: doc["executions"].pop("b"))
    assert port.record("sw", fencing.BY_NAME, "eng").value == "a"
    fencing.write(store, "sw", lambda doc: doc["executions"].update(c={"execution_id": "c"}))
    fencing.write(store, "sw", lambda doc: doc["executions"].pop("a"))
    assert port.record("sw", fencing.BY_NAME, "eng") is None
    assert port.sections("sw", (fencing.BY_NAME,)) == {fencing.BY_NAME: {}}


def test_name_heads_pick_the_later_row_on_a_tie() -> None:
    from scripts.swarm import fencing

    rows = {
        "a": _row("a", "eng", 1),
        "b": _row("b", "eng", 1),
        "c": _row("c", "eng", 0),
        "d": {"name": 3, "generation": 9},
    }
    assert fencing._heads(rows) == {"eng": "b"}
    assert fencing._heads({"e": {"name": "x", "generation": 1.5}}) == {"x": "e"}


@pytest.mark.feature("swarm-seat-admission-race")
def test_the_seat_index_follows_the_newest_execution_of_each_seat(store: Any) -> None:
    from scripts.swarm import fencing

    port = _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["executions"].update(a=_row("a", "eng", 1), b=_row("b", "ci", 2)))
    assert port.record("sw", fencing.BY_SEAT, "eng-1").value == "b"
    fencing.write(store, "sw", lambda doc: doc["executions"].pop("b"))
    assert port.record("sw", fencing.BY_SEAT, "eng-1").value == "a"
    fencing.write(store, "sw", lambda doc: doc["executions"].pop("a"))
    assert port.sections("sw", (fencing.BY_SEAT,)) == {fencing.BY_SEAT: {}}


def test_moving_rows_into_the_archive_writes_only_the_moved_rows(store: Any) -> None:
    from scripts.swarm import fencing

    port = _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["archive"].update({str(i): _row(str(i), "old", 0) for i in range(5)}))
    fencing.write(store, "sw", lambda doc: doc["executions"].update(a=_row("a", "eng", 1)))
    count = len(_log(store))

    def move(doc: dict[str, Any]) -> None:
        fencing.hydrate_archive(store, doc)
        doc["archive"]["a"] = doc["executions"].pop("a")

    fencing.write(store, "sw", move)
    entries = _log(store)
    assert len(entries) == count + 1
    assert entries[-1]["records"] == "5"
    assert port.record("sw", "archive", "a").value == _row("a", "eng", 1)
    assert port.record("sw", fencing.ARCHIVED_NAMES, "eng").value == "a"
    assert set(fencing.read(store, "sw")["archive"]) == {"0", "1", "2", "3", "4", "a"}
    bare = {"executions": {}, "archive": {}, fencing.RECORDS_SLUG: "sw"}
    assert fencing.execution_row(store, bare, "a") == _row("a", "eng", 1)
    assert fencing.execution_row(store, bare, "none") is None


def test_authority_reads_single_records(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"a": 1}))
    fencing.write(store, "sw", lambda doc: doc["journals"].update(t2=[{"a": 2}]))
    assert fencing.authority_held(store, "sw", "t1")
    assert fencing.authority_held(store, "sw", "t2")
    assert not fencing.authority_held(store, "sw", "t3")


def test_the_authority_check_reads_only_the_claims_and_journals_sections(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import fencing
    from scripts.tick.adapters.records_redis import RedisRecords

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"a": 1}))
    fencing.write(store, "sw", lambda doc: doc["archive"].update(x=_row("x", "old", 0)))
    read: list[tuple[str, ...]] = []
    original = RedisRecords.sections

    def spy(self: RedisRecords, slug: str, names: Any) -> Any:
        read.append(tuple(names))
        return original(self, slug, names)

    monkeypatch.setattr(RedisRecords, "sections", spy)
    assert fencing.authority_held(store, "sw", "t1")
    assert not fencing.authority_held(store, "sw", "t3")
    assert read == [("claims", "journals"), ("claims", "journals")]


def test_the_authority_check_holds_on_a_swarm_not_yet_migrated(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing

    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"a": 1}))
    fencing.write(store, "sw", lambda doc: doc["journals"].update(t2=[{"a": 2}]))
    fencing.write(store, "sw", lambda doc: doc["archive"].update(x=_row("x", "old", 0)))
    read: list[tuple[str, ...]] = []
    original = fencing.WholeDocumentRecords.sections

    def spy(self: Any, slug: str, names: Any) -> Any:
        read.append(tuple(names))
        return original(self, slug, names)

    monkeypatch.setattr(fencing.WholeDocumentRecords, "sections", spy)
    assert fencing.authority_held(store, "sw", "t1")
    assert fencing.authority_held(store, "sw", "t2")
    assert not fencing.authority_held(store, "sw", "t3")
    assert read == [("claims", "journals")] * 3


def test_the_authority_check_reads_the_records_of_a_migrated_swarm_on_any_backend(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"a": 1}))
    monkeypatch.setattr(fencing.state, "backend", lambda *_: "bus")
    assert fencing.authority_held(store, "sw", "t1")
    assert not fencing.authority_held(store, "sw", "t3")


def test_scalars_are_put_and_removed_as_meta_records(store: Any) -> None:
    from scripts.swarm import fencing

    port = _migrated(store)
    fencing.write(store, "sw", lambda doc: doc.update(grants_disabled="yes", extra=[1]))
    assert port.record("sw", "meta", "grants_disabled").value == "yes"
    assert fencing.read(store, "sw")["extra"] == [1]
    fencing.write(store, "sw", lambda doc: doc.pop("extra"))
    assert port.record("sw", "meta", "extra") is None
    assert "extra" not in fencing.read(store, "sw")


def test_a_saved_export_restores_onto_records(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["archive"].update(x=_row("x", "old", 0)))
    fencing.write(store, "sw", lambda doc: doc["grants"].update(g={"n": 1}))
    saved = {**fencing.read(store, "sw"), fencing.MOVED: fencing.RECORDS}
    fencing.write(store, "sw", lambda doc: doc["grants"].update(h={"n": 2}))
    fencing.write(store, "sw", lambda doc: doc["archive"].update(y=_row("y", "old", 0)))

    fencing.replace(store, "sw", saved)

    restored = fencing.read(store, "sw")
    assert restored["grants"] == {"g": {"n": 1}}
    assert set(restored["archive"]) == {"x"}
    assert restored[fencing.RECORDS_SLUG] == "sw"
    assert "archive_ref" not in restored
    assert fencing.MOVED not in restored


def test_a_records_write_aborts_a_watched_transaction(store: Any) -> None:
    from redis.exceptions import WatchError

    from scripts.swarm import fencing

    _migrated(store)
    with store.redis.pipeline() as pipe:
        fencing.watch(store, "sw", pipe)
        fencing.write(store, "sw", lambda doc: doc.update(epoch=3))
        pipe.multi()
        pipe.set("probe", "1")
        with pytest.raises(WatchError):
            pipe.execute()
    assert store.redis.get("probe") is None
    port = fencing._port(store)
    assert store.redis.hget(port.key("sw", "touched"), "sw:records") == store.redis.get(port.revision_key("sw"))
    assert store.redis.hget(_document_key(store), "sw:records") is None


def test_a_document_write_aborts_a_watched_transaction(store: Any) -> None:
    from redis.exceptions import WatchError

    from scripts.swarm import fencing

    with store.redis.pipeline() as pipe:
        fencing.watch(store, "sw", pipe)
        fencing.write(store, "sw", lambda doc: doc.update(epoch=3))
        pipe.multi()
        pipe.set("probe", "1")
        with pytest.raises(WatchError):
            pipe.execute()


def test_a_migration_racing_another_migration_writes_nothing(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing

    fencing.read(store, "sw")
    real = fencing.hydrate_archive
    calls: list[int] = []

    def racing(saved: Any, doc: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            monkeypatch.setattr(fencing, "hydrate_archive", real)
            fencing.migrate_records(store, "sw", writers_upgraded=True)
        real(saved, doc)

    monkeypatch.setattr(fencing, "hydrate_archive", racing)
    assert fencing.migrate_records(store, "sw", writers_upgraded=True) == 0
    assert calls == [1]
    assert fencing.records(store, "sw").layout("sw") == fencing.RECORDS


def test_a_whole_document_batch_keeps_the_external_archive(store: Any) -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import FencedBatch, RecordWrite

    fencing.write(store, "sw", lambda doc: doc["archive"].update(z=_row("z", "old", 0)))
    fencing.migrate_archive(store, "sw", writers_upgraded=True)
    port = fencing.WholeDocumentRecords(store)
    port.fenced_batch("sw", FencedBatch((RecordWrite("put", "grants", "g", 0, {"n": 1}),)))
    doc = fencing.read(store, "sw")
    assert doc["grants"] == {"g": {"n": 1}}
    assert doc["archive"] == {"z": _row("z", "old", 0)}


def test_the_fenced_batch_checks_the_lease_and_writes_all_or_nothing(store: Any) -> None:
    from scripts.tick.adapters.records_redis import RedisRecords
    from scripts.tick.ports.records import (
        BLIND,
        FencedBatch,
        LeaseFence,
        RecordWrite,
        RevisionConflict,
        StaleLease,
    )

    port = RedisRecords(store.redis)
    lease = {"owner": "home", "epoch": 2, "expires_at": 500}
    port.fenced_batch("sw", FencedBatch((RecordWrite("put", "meta", "lease", 0, lease),)))
    good = RecordWrite("put", "grants", "g", 0, {"n": 1})
    for fence in (LeaseFence("other", 2, 100), LeaseFence("home", 3, 100), LeaseFence("home", 2, 500)):
        with pytest.raises(StaleLease, match="FENCE_STALE"):
            port.fenced_batch("sw", FencedBatch((good,), fence))
    with pytest.raises(RevisionConflict, match="FENCE_CONFLICT"):
        port.fenced_batch("sw", FencedBatch((good, RecordWrite("put", "grants", "h", 9, {"n": 2}))))
    assert port.sections("sw", ("grants",)) == {"grants": {}}

    revision = port.fenced_batch("sw", FencedBatch((good,), LeaseFence("", 2, 499)))
    assert port.record("sw", "grants", "g").__dict__ == {"revision": revision, "value": {"n": 1}}
    with pytest.raises(RevisionConflict):
        port.fenced_batch("sw", FencedBatch((RecordWrite("check", "grants", "g", 0),)))
    port.fenced_batch("sw", FencedBatch((RecordWrite("delete", "grants", "g", revision),)))
    port.fenced_batch("sw", FencedBatch((RecordWrite("delete", "grants", "gone", BLIND),)))
    assert port.record("sw", "grants", "g") is None
    port.fenced_batch("sw", FencedBatch((RecordWrite("put", "meta", "lease", revision - 1, None),)))
    with pytest.raises(StaleLease, match="no controller lease"):
        port.fenced_batch("sw", FencedBatch((good,), LeaseFence("home", 2, 1)))
    store.redis.hdel(port.key("sw", "meta"), "lease")
    with pytest.raises(StaleLease, match="no controller lease"):
        port.fenced_batch("sw", FencedBatch((good,), LeaseFence("home", 2, 1)))


def test_the_fence_log_is_a_capped_stream(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick.adapters import records_redis
    from scripts.tick.ports.records import BLIND, FencedBatch, RecordWrite

    monkeypatch.setattr(records_redis, "LOG_CAP", 3)
    port = records_redis.RedisRecords(store.redis)
    for index in range(5):
        port.fenced_batch("sw", FencedBatch((RecordWrite("put", "fences", "f", BLIND, index),)))
    entries = _log(store)
    assert [entry["revision"] for entry in entries] == ["3", "4", "5"]
    assert entries[-1] == {"revision": "5", "owner": "", "records": "1"}


def test_an_unrelated_script_error_is_raised_unchanged(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import ResponseError

    from scripts.tick.adapters.records_redis import RedisRecords
    from scripts.tick.ports.records import FencedBatch, RecordWrite

    port = RedisRecords(store.redis)
    store.redis.set(port.key("sw", "grants"), "not a hash")
    with pytest.raises(ResponseError) as raised:
        port.fenced_batch("sw", FencedBatch((RecordWrite("put", "grants", "g", 0, 1),)))
    assert "FENCE" not in str(raised.value)


def test_the_batch_call_lists_keys_and_arguments_in_script_order(store: Any) -> None:
    from scripts.tick.adapters.records_redis import RedisRecords
    from scripts.tick.ports.records import FencedBatch, LeaseFence, RecordWrite

    port = RedisRecords(store.redis, "p")
    keys, args = port.batch_call(
        "sw",
        FencedBatch(
            (RecordWrite("put", "grants", "g", 4, {"n": 1}), RecordWrite("delete", "claims", "t", 2)),
            LeaseFence("home", 3, 9),
        ),
    )
    assert keys == [
        "p:{sw}:fence:revision",
        "p:{sw}:fence:log",
        "p:{sw}:fence:meta",
        "p:{sw}:fence:touched",
        "p:{sw}:fence:grants",
        "p:{sw}:fence:claims",
    ]
    assert args == [
        json.dumps({"owner": "home", "epoch": 3, "now_ms": 9}),
        1000,
        "home",
        "sw:records",
        "g",
        4,
        "put",
        '{"n":1}',
        "t",
        2,
        "delete",
        "",
    ]
    assert port.batch_call("sw", FencedBatch(()))[1] == ["", 1000, "", "sw:records"]
    assert RedisRecords(store.redis, "p", touched="doc").batch_call("sw", FencedBatch(()))[0][3] == "doc"


def test_the_whole_document_port_reads_sections_and_records(store: Any) -> None:
    from scripts.swarm import fencing

    fencing.write(store, "sw", lambda doc: doc["executions"].update(a=_row("a", "eng", 1)))
    fencing.write(store, "sw", lambda doc: doc["archive"].update(z=_row("z", "old", 0)))
    port = fencing.WholeDocumentRecords(store)
    revision = _document(store).revision
    found = port.sections("sw", ("meta", "executions", "by-name", "archive"))
    assert found["executions"]["a"].__dict__ == {"revision": revision, "value": _row("a", "eng", 1)}
    assert found["by-name"]["eng"].value == "a"
    assert found["meta"]["epoch"].value == 0
    assert "executions" not in found["meta"]
    assert found["archive"]["z"].value == _row("z", "old", 0)
    assert port.record("sw", "executions", "missing") is None
    single = port.record("sw", "executions", "a")
    assert single is not None
    assert single.__dict__ == {"revision": revision, "value": _row("a", "eng", 1)}


def test_the_whole_document_port_fences_and_applies_a_batch(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease
    from scripts.tick.ports.records import BLIND, FencedBatch, LeaseFence, RecordWrite, RevisionConflict, StaleLease

    held = lease.acquire(store, "sw", "home")
    assert held is not None
    port = fencing.WholeDocumentRecords(store)
    revision = _document(store).revision
    fence = LeaseFence("home", held.epoch, clock[0])
    for stale in (
        LeaseFence("other", held.epoch, clock[0]),
        LeaseFence("home", held.epoch + 1, clock[0]),
        LeaseFence("home", held.epoch, held.expires_at),
    ):
        with pytest.raises(StaleLease, match=f"^{fencing.STALE}$"):
            port.fenced_batch("sw", FencedBatch((), stale))
    with pytest.raises(RevisionConflict, match="grants/g is not at revision 3"):
        port.fenced_batch("sw", FencedBatch((RecordWrite("put", "grants", "g", 3, 1),), fence))
    with pytest.raises(RevisionConflict):
        port.fenced_batch("sw", FencedBatch((RecordWrite("check", "meta", "epoch", 0),)))

    written = port.fenced_batch(
        "sw",
        FencedBatch(
            (
                RecordWrite("put", "grants", "g", 0, {"n": 1}),
                RecordWrite("put", "meta", "grants_disabled", revision, "off"),
                RecordWrite("put", "by-name", "eng", 0, "ignored"),
                RecordWrite("put", "by-seat", "eng-1", 0, "ignored"),
                RecordWrite("put", "archive", "z", BLIND, _row("z", "old", 0)),
                RecordWrite("check", "meta", "epoch", revision),
            ),
            LeaseFence("", held.epoch, clock[0]),
        ),
    )
    doc = fencing.read(store, "sw")
    assert written == _document(store).revision
    assert doc["grants"] == {"g": {"n": 1}}
    assert doc["grants_disabled"] == "off"
    assert doc["archive"] == {"z": _row("z", "old", 0)}
    assert fencing.read_lease(store, "sw") == {"lease": held.__dict__}

    port.fenced_batch(
        "sw",
        FencedBatch(
            (RecordWrite("delete", "grants", "g", written), RecordWrite("delete", "meta", "grants_disabled", written))
        ),
    )
    doc = fencing.read(store, "sw")
    assert doc["grants"] == {}
    assert doc["grants_disabled"] == ""
    assert "grants_disabled" not in json.loads(_document(store).value)


def test_the_whole_document_port_refuses_a_concurrent_document_write(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.redis_state import RedisStateStore
    from scripts.swarm import fencing
    from scripts.tick.ports.records import BLIND, FencedBatch, RecordWrite, RevisionConflict

    port = fencing.WholeDocumentRecords(store)
    port.sections("sw", ("meta",))
    real = RedisStateStore.update

    def raced(self: RedisStateStore, key: str, value: bytes, revision: int) -> int:
        real(self, key, value, revision)
        return real(self, key, value, revision)

    monkeypatch.setattr(RedisStateStore, "update", raced)
    with pytest.raises(RevisionConflict) as refused:
        port.fenced_batch("sw", FencedBatch((RecordWrite("put", "grants", "g", BLIND, 1),)))
    assert str(refused.value) == str(refused.value.__cause__)
    assert "not at revision" in str(refused.value)


def test_the_migration_command_needs_the_writer_rollout(
    store: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import fencing, records_migration

    monkeypatch.setattr(records_migration.store, "connect", lambda: store)
    with pytest.raises(SystemExit):
        records_migration.main(["sw"])
    assert (
        capsys.readouterr()
        .err.rstrip()
        .endswith(": error: upgrade every live fencing reader and writer before migrating to per record keys")
    )
    records_migration.main(["sw", "--writers-upgraded"])
    assert capsys.readouterr().out.strip() == "2"
    assert fencing.records(store, "sw").layout("sw") == fencing.RECORDS


def test_a_document_write_in_flight_across_the_move_lands_on_the_records(store: Any) -> None:
    from scripts.swarm import fencing

    fencing.read(store, "sw")
    calls: list[int] = []

    def change(doc: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            fencing.migrate_records(store, "sw", writers_upgraded=True)
        doc["grants"]["g"] = {"n": 1}

    fencing.write(store, "sw", change)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["grants"] == {"g": {"n": 1}}
    assert json.loads(_document(store).value)[fencing.MOVED] == fencing.RECORDS
    assert "g" not in json.loads(_document(store).value)["grants"]


def test_a_record_the_change_read_is_checked_at_the_write(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["claims"].update(t1={"agent": "a"}))
    calls: list[int] = []

    def outer(doc: dict[str, Any]) -> None:
        calls.append(1)
        seen = doc["claims"].get("t1")
        if len(calls) == 1:
            fencing.write(store, "sw", lambda other: other["claims"].update(t1={"agent": "b"}))
        doc["executions"]["e"] = {"claim": seen}

    fencing.write(store, "sw", outer)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["executions"]["e"] == {"claim": {"agent": "b"}}


def test_an_absent_record_the_change_read_is_checked_at_the_write(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    calls: list[int] = []

    def outer(doc: dict[str, Any]) -> None:
        calls.append(1)
        held = "t9" in doc["claims"]
        if len(calls) == 1:
            fencing.write(store, "sw", lambda other: other["claims"].update(t9={"agent": "b"}))
        doc["grants"]["g"] = {"held": held}

    fencing.write(store, "sw", outer)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["grants"] == {"g": {"held": True}}


def test_a_section_the_change_scanned_is_checked_whole(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    fencing.write(store, "sw", lambda doc: doc["grants"].update(g={"n": 1}, h={"n": 1}))
    calls: list[int] = []

    def outer(doc: dict[str, Any]) -> None:
        calls.append(1)
        total = sum(row["n"] for row in doc["grants"].values())
        if len(calls) == 1:
            fencing.write(store, "sw", lambda other: other["grants"].update(h={"n": 5}))
        doc["registrations"]["r"] = {"total": total}

    fencing.write(store, "sw", outer)
    assert len(calls) == 2
    assert fencing.read(store, "sw")["registrations"] == {"r": {"total": 6}}


def test_a_fenced_change_leaves_the_lease_to_the_fence(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease

    held = lease.acquire(store, "sw", "home")
    assert held is not None
    _migrated(store)
    calls: list[int] = []

    def change(doc: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            clock[0] += lease.ttl_ms() - lease.tick_ms()
            lease.renew(store, "sw", held)
        doc["intents"]["i"] = {"n": 1}

    lease.fenced(store, "sw", held, change)
    assert calls == [1]
    assert fencing.read(store, "sw")["intents"] == {"i": {"n": 1}}


def test_an_unfenced_change_that_read_the_lease_retries_after_a_renewal(store: Any, clock: list[int]) -> None:
    from scripts.swarm import fencing, lease

    held = lease.acquire(store, "sw", "home")
    assert held is not None
    _migrated(store)
    calls: list[int] = []

    def change(doc: dict[str, Any]) -> None:
        calls.append(1)
        owner = doc["lease"]["owner"]
        if len(calls) == 1:
            clock[0] += lease.ttl_ms() - lease.tick_ms()
            lease.renew(store, "sw", held)
        doc["intents"]["i"] = {"owner": owner}

    fencing.write(store, "sw", change)
    assert len(calls) == 2
    unread: list[int] = []

    def blind(doc: dict[str, Any]) -> None:
        unread.append(1)
        if len(unread) == 1:
            clock[0] += lease.ttl_ms() - lease.tick_ms()
            lease.renew(store, "sw", held)
        doc["intents"]["j"] = {"n": 1}

    fencing.write(store, "sw", blind)
    assert unread == [1]


def test_reads_remember_single_keys_and_whole_scans() -> None:
    import copy

    from scripts.swarm import fencing

    single = fencing.Reads({"a": 1, "b": 2})
    assert single["a"] == 1
    assert single.get("c") is None
    assert single.get("c", 7) == 7
    assert "d" not in single
    assert single.setdefault("e", 5) == 5
    assert single.pop("b") == 2
    assert single.pop("z", 0) == 0
    assert single.seen == {"a", "c", "d", "e", "b", "z"}
    assert not single.whole
    scans: list[Any] = [
        list,
        len,
        lambda found: list(found.keys()),
        lambda found: list(found.values()),
        lambda found: list(found.items()),
        lambda found: list(reversed(found)),
        lambda found: found == {"a": 1},
        lambda found: found != {"a": 1},
        lambda found: found.copy(),
        copy.copy,
        copy.deepcopy,
    ]
    for scan in scans:
        found = fencing.Reads({"a": 1})
        scan(found)
        assert found.whole
    plain = copy.deepcopy(fencing.Reads({"a": {"b": 1}}))
    assert type(plain) is dict and plain == {"a": {"b": 1}}
    assert type(copy.copy(fencing.Reads({"a": 1}))) is dict
    assert fencing.Reads({"a": 1}).copy() == {"a": 1}
    assert fencing.Reads({"a": 1}) == {"a": 1}
    assert not (fencing.Reads({"a": 1}) != {"a": 1})
    assert fencing.Reads({"a": 1}) != {"a": 2}


def test_the_read_set_names_scalars_sections_and_whole_scans() -> None:
    from scripts.swarm import fencing

    doc = fencing._track({**fencing.EMPTY, "archive": {"x": 1}, "grants": {"g": 1}})
    doc["executions"].get("e")
    list(doc["grants"].values())
    doc.get("epoch")
    doc.get("archive_ref")
    reads = fencing._read_set(doc)
    assert reads["meta"] == {"epoch"}
    assert reads["executions"] == {"e"}
    assert reads["grants"] is None
    assert reads["claims"] == set()
    assert "archive" not in reads
    assert type(doc.untracked("archive")) is dict
    assert "archive" not in doc.seen
    list(doc)
    assert fencing._read_set(doc)["meta"] is None


def test_checks_skip_written_records_and_a_fenced_lease() -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import Record, RecordWrite

    loaded = {
        "meta": {"lease": Record(3, None), "epoch": Record(4, 1)},
        "grants": {"g": Record(5, 1), "h": Record(6, 1)},
        "claims": {},
    }
    reads: dict[str, set[str] | None] = {"meta": {"lease", "epoch"}, "grants": None, "claims": {"t"}}
    written = [RecordWrite("put", "grants", "g", 5, 2)]
    assert fencing._checks(reads, loaded, written, False) == [
        RecordWrite("check", "claims", "t", 0),
        RecordWrite("check", "grants", "h", 6),
        RecordWrite("check", "meta", "epoch", 4),
        RecordWrite("check", "meta", "lease", 3),
    ]
    assert fencing._checks(reads, loaded, written, True) == [
        RecordWrite("check", "claims", "t", 0),
        RecordWrite("check", "grants", "h", 6),
        RecordWrite("check", "meta", "epoch", 4),
    ]
    assert fencing._checks({"intents": None}, {}, [], False) == []


def test_queue_write_stages_the_next_document_revision(store: Any) -> None:
    from scripts.events.redis_state import RedisStateStore

    states = RedisStateStore(store.redis, "probe")
    first = states.create("k", b"one")
    with store.redis.pipeline() as pipe:
        pipe.multi()
        assert states.queue_write(pipe, "k", b"two", first) == first + 1
        pipe.execute()
    entry = states.get("k")
    assert entry is not None and (entry.value, entry.revision) == (b"two", first + 1)
    assert [found.value for found in states.watch("k")] == [b"two"]
    assert store.redis.get(states.revision_key) == str(first + 1)
    with store.redis.pipeline() as pipe:
        pipe.multi()
        states.queue_write(pipe, "k", b"three", first + 1)
        pipe.execute()
    assert [found.value for found in states.watch("k")] == [b"three"]


def test_a_change_that_adds_or_drops_sections_writes_their_records_and_name_heads() -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import BLIND, Record, RecordWrite

    before = {"executions": {"a": _row("a", "eng", 1)}, "grants": {"g": {"n": 1}}, "epoch": 1}
    loaded = {"meta": {"epoch": Record(4, 1)}, "grants": {"g": Record(7, {"n": 1})}}
    assert fencing._changes(before, {}, loaded) == [
        RecordWrite("delete", "meta", "epoch", 4),
        RecordWrite("delete", "executions", "a", BLIND),
        RecordWrite("delete", "grants", "g", 7),
        RecordWrite("delete", "by-name", "eng", BLIND),
        RecordWrite("delete", "by-seat", "eng-1", BLIND),
    ]
    assert fencing._changes({}, {"executions": {"a": _row("a", "eng", 1)}, "grants": {"g": 1}}, {}) == [
        RecordWrite("put", "executions", "a", BLIND, _row("a", "eng", 1)),
        RecordWrite("put", "grants", "g", BLIND, 1),
        RecordWrite("put", "by-name", "eng", BLIND, "a"),
        RecordWrite("put", "by-seat", "eng-1", BLIND, "a"),
    ]


def test_reads_compare_whole_and_copy_through_the_memo() -> None:
    import copy

    from scripts.swarm import fencing

    assert fencing.Reads({}).whole is False
    shared = {"n": 1}
    reads = fencing.Reads({"x": shared})
    assert reads.__eq__({"x": {"n": 1}}) is True
    assert reads.__ne__({"x": {"n": 1}}) is False
    assert reads.whole
    copied = copy.deepcopy([shared, reads])
    assert copied[1] == {"x": {"n": 1}}
    assert copied[1]["x"] is copied[0]
    added = fencing.Reads({})
    assert added.setdefault("k", 2) == 2
    assert added == {"k": 2}
    assert added.seen == {"k"}


def test_assembling_meta_without_a_layout_keeps_its_scalars() -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import Record

    doc = fencing._assemble("sw", {"meta": {"epoch": Record(1, 3)}})
    assert doc["epoch"] == 3
    assert doc[fencing.RECORDS_SLUG] == "sw"


def test_a_records_change_sees_its_swarm_and_leaves_the_empty_template(store: Any) -> None:
    from scripts.swarm import fencing

    _migrated(store)
    assert fencing.write(store, "sw", lambda doc: doc[fencing.RECORDS_SLUG]) == "sw"
    fencing.write(store, "sw", lambda doc: doc["archive"].update(y=_row("y", "old", 0)))
    assert fencing.EMPTY["archive"] == {}


def test_a_migration_that_keeps_racing_gives_up(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError
    from scripts.tick.adapters.records_redis import RedisRecords

    monkeypatch.setattr(fencing, "ATTEMPTS", 2)
    monkeypatch.setattr(RedisRecords, "move", lambda self, slug, watched, plan: None)
    with pytest.raises(SwarmError, match="^the swarm fencing state kept changing; nothing was committed$"):
        fencing.migrate_records(store, "sw", writers_upgraded=True)


def test_a_document_restore_drops_the_records_marker(store: Any) -> None:
    from scripts.swarm import fencing

    fencing.replace(store, "sw", {fencing.RECORDS_SLUG: "sw", "epoch": 3})
    stored = json.loads(_document(store).value)
    assert stored["epoch"] == 3
    assert fencing.RECORDS_SLUG not in stored


def test_a_whole_document_batch_on_a_new_swarm_imports_it_first(store: Any) -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import BLIND, FencedBatch, RecordWrite

    port = fencing.WholeDocumentRecords(store)
    port.fenced_batch(
        "sw",
        FencedBatch((RecordWrite("put", "grants", "g", BLIND, 1), RecordWrite("delete", "claims", "absent", BLIND))),
    )
    assert fencing.read(store, "sw")["grants"] == {"g": 1}


def test_a_whole_document_archive_batch_keeps_the_archive_external(store: Any) -> None:
    from scripts.swarm import fencing
    from scripts.tick.ports.records import BLIND, FencedBatch, RecordWrite

    fencing.write(store, "sw", lambda doc: doc["archive"].update(z=_row("z", "old", 0)))
    fencing.migrate_archive(store, "sw", writers_upgraded=True)
    port = fencing.WholeDocumentRecords(store)
    port.fenced_batch("sw", FencedBatch((RecordWrite("put", "archive", "y", BLIND, _row("y", "old", 1)),)))
    stored = json.loads(_document(store).value)
    assert stored["archive"] == {}
    assert stored["archive_ref"].startswith("sw:archive:")
    assert set(port.sections("sw", ("archive",))["archive"]) == {"y", "z"}


def test_records_read_every_section_in_one_transaction(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick.adapters.records_redis import RedisRecords

    real = store.redis.pipeline
    seen: list[dict[str, Any]] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(*args, **kwargs)

    port = RedisRecords(store.redis)
    assert port.layout("sw") == ""
    monkeypatch.setattr(store.redis, "pipeline", spy)
    assert port.sections("sw", ("grants", "claims")) == {"grants": {}, "claims": {}}
    assert seen == [{"transaction": True}]


def test_a_move_gives_way_when_a_records_batch_lands_under_its_watch(store: Any) -> None:
    from scripts.tick.adapters.records_redis import RedisRecords
    from scripts.tick.ports.records import FencedBatch, RecordWrite

    port = RedisRecords(store.redis)

    def plan(pipe: Any) -> tuple[Any, FencedBatch]:
        port.fenced_batch("sw", FencedBatch((RecordWrite("put", "grants", "g", 0, {"n": 1}),)))
        return (lambda staged: None), FencedBatch((RecordWrite("put", "grants", "h", 0, {"n": 2}),))

    assert port.move("sw", (), plan) is None
    assert port.record("sw", "grants", "h") is None
    assert port.record("sw", "grants", "g") is not None


def test_an_import_that_loses_the_create_race_reads_the_winner(store: Any) -> None:
    from scripts.events.bus import StateConflict
    from scripts.swarm import fencing

    class Racing:
        def __init__(self) -> None:
            self.reads: list[str] = []
            self.created: list[str] = []

        def get(self, slug: str) -> Any:
            self.reads.append(slug)
            return None if len(self.reads) == 1 else "winner"

        def create(self, slug: str, value: bytes) -> None:
            self.created.append(slug)
            raise StateConflict("fixture contention")

    racing = Racing()
    assert fencing._entry(racing, store, "sw") == "winner"
    assert racing.reads == ["sw", "sw"]
    assert racing.created == ["sw"]
