"""One revisioned document per swarm holds every write the controller lease fences, so each commits whole or not at all."""

import copy
import json
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from contextvars import ContextVar
from hashlib import sha256
from itertools import batched
from random import uniform
from typing import Any, TypeVar, cast

from scripts.events import state
from scripts.events.bus import StateConflict
from scripts.events.redis_state import RedisStateStore
from scripts.inbox.record_step import apart
from scripts.tick.adapters.records_redis import LAYOUT, META, RedisRecords, fence_key
from scripts.tick.ports.records import (
    BLIND,
    FencedBatch,
    LeaseFence,
    Record,
    Records,
    RecordWrite,
    RevisionConflict,
    StaleLease,
)

BUCKET = "fencing"
COUNTERS = "counters"
IDENTITY_CONFLICTS = "identity-conflicts"
STALE_REJECTIONS = "stale-generation-rejections"
ATTEMPTS = 16
CONTENTION = "the swarm fencing state kept changing; nothing was committed"
EMPTY: dict[str, Any] = {
    "lease": None,
    "legacy_owner": "",
    "epoch": 0,
    "leader_changes": 0,
    "intents": {},
    "orphans": {},
    "executions": {},
    "archive": {},
    "grants": {},
    "registrations": {},
    "grants_disabled": "",
    "claims": {},
    "journals": {},
    "fences": {},
    "operations": {},
}
HASHES = {
    "executions": "executions",
    "archive": "executions-archive",
    "intents": "controller-intents",
    "grants": "launch-grants",
    "registrations": "launch-registrations",
    "operations": "runtime-operations",
}
LEGACY_OWNER = "control-owner"
LEGACY_COUNTERS = {"epoch": "control-epoch", "leader_changes": "controller-leader-changes"}
LEGACY_CLAIMS = "task-authority"
LEGACY_FENCES = "heartbeat-sequence"
LEGACY_JOURNALS = "claim-journal"
LEGACY_DISABLED = "launch-grants-disabled"
LEGACY_ORPHANS = "controller-orphans"
T = TypeVar("T")
RECORDS = "records"
DOCUMENT = "document"
RECORDS_SLUG = "records_slug"
ARCHIVE = "archive"
ARCHIVE_REF = "archive_ref"
BY_NAME = "by-name"
BY_SEAT = "by-seat"
ARCHIVED_NAMES = "archived-names"
NAMES_AT_ONCE = 400
INDEXED = ""
MOVED = "moved_to"
SECTIONS = tuple(name for name, value in EMPTY.items() if isinstance(value, dict))
LOADED = (META, *(name for name in SECTIONS if name != ARCHIVE), BY_NAME, BY_SEAT)
STALE = "the controller lease is stale"
HYDRATED: ContextVar[dict[str, dict[str, Record]] | None] = ContextVar("fencing_hydrated", default=None)


def unavailable() -> tuple[type[BaseException], ...]:
    from scripts.swarm.store import store_errors

    return (*store_errors(), *state.unavailable())


def now_ms() -> int:
    return round(time.time() * 1000)


def _project_executions(value: bytes) -> bytes:
    return _encode(json.loads(value)["executions"])


def _states(store: Any) -> Any:
    states = state.for_store(store, BUCKET)
    if isinstance(states, RedisStateStore):
        states.projection = _project_executions
    return states


def _task(key: str) -> str:
    return key.rsplit(":", 1)[1]


def _scan(store: Any, slug: str, part: str) -> Any:
    """Walks the keyspace for slug's legacy part keys only when the swarm kept a legacy controller epoch."""
    if not store.redis.exists(store.key(slug, LEGACY_COUNTERS["epoch"])):
        return iter(())
    return store.redis.scan_iter(match=store.key(slug, part, "*"))


def _values(store: Any, slug: str, part: str) -> Any:
    for key in _scan(store, slug, part):
        if found := store.redis.get(key):
            yield key, found


def _lists(store: Any, slug: str, part: str) -> Any:
    for key in _scan(store, slug, part):
        if found := store.redis.lrange(key, 0, -1):
            yield key, found


def _legacy(store: Any, slug: str) -> dict:
    doc = {**EMPTY}
    raw = store.redis.get(store.key(slug, LEGACY_OWNER))
    if raw and raw.startswith("{"):
        doc["lease"] = json.loads(raw)
    elif raw:
        doc["legacy_owner"] = raw
    for field, part in LEGACY_COUNTERS.items():
        doc[field] = int(store.redis.get(store.key(slug, part)) or 0)
    for section, part in HASHES.items():
        doc[section] = {key: json.loads(raw) for key, raw in store.redis.hgetall(store.key(slug, part)).items()}
    doc["claims"] = {_task(key): json.loads(raw) for key, raw in _values(store, slug, LEGACY_CLAIMS)}
    doc["fences"] = {key: json.loads(raw) for key, raw in _values(store, slug, LEGACY_FENCES)}
    doc["journals"] = {
        _task(key): [json.loads(row) for row in rows] for key, rows in _lists(store, slug, LEGACY_JOURNALS)
    }
    doc["grants_disabled"] = store.redis.get(store.key(slug, LEGACY_DISABLED)) or ""
    doc["orphans"] = {key: int(value) for key, value in store.redis.hgetall(store.key(slug, LEGACY_ORPHANS)).items()}
    return doc


def _encode(doc: dict) -> bytes:
    return json.dumps(doc, separators=(",", ":")).encode()


def _entry(states: Any, store: Any, slug: str) -> Any:
    entry = states.get(slug)
    if entry is not None:
        return entry
    try:
        states.create(slug, _encode(_legacy(store, slug)))
    except StateConflict:
        pass
    return states.get(slug)


def _decode(value: bytes) -> dict[str, Any]:
    return {**copy.deepcopy(EMPTY), **json.loads(value)}


def _port(store: Any) -> RedisRecords:
    return RedisRecords(store.redis, touched=_states(store).watch_key)


def _migrated(store: Any, slug: str) -> RedisRecords | None:
    if state.backend() != "redis":
        return None
    return _port(store) if RedisRecords(store.redis).layout(slug) == RECORDS else None


def _assemble(slug: str, loaded: dict[str, dict[str, Record]]) -> dict[str, Any]:
    doc = copy.deepcopy(EMPTY)
    for name, rows in loaded.items():
        values = {key: found.value for key, found in rows.items()}
        if name == META:
            values.pop(LAYOUT, None)
            doc.update(values)
        elif name in SECTIONS:
            doc[name] = values
    doc[RECORDS_SLUG] = slug
    return doc


def _read_records(store: Any, slug: str) -> dict[str, Any]:
    return _assemble(slug, RedisRecords(store.redis).sections(slug, (*LOADED, ARCHIVE)))


def _heads(rows: dict[str, Any]) -> dict[str, str]:
    return _keyed_heads(rows, "name")


def _seat_heads(rows: dict[str, Any]) -> dict[str, str]:
    """The newest execution key of each seat, which two admissions to one seat both write."""
    return _keyed_heads(rows, "seat")


def _keyed_heads(rows: dict[str, Any], field: str) -> dict[str, str]:
    found: dict[str, tuple[Any, str]] = {}
    for key, row in rows.items():
        owner, generation = row.get(field), row.get("generation")
        if isinstance(owner, str) and isinstance(generation, int | float):
            found[owner] = max((generation, key), found.get(owner, (generation, key)))
    return {owner: key for owner, (_, key) in found.items()}


def _expected(loaded: dict[str, dict[str, Record]], section: str, key: str) -> int:
    if section not in loaded:
        return BLIND
    found = loaded[section].get(key)
    return 0 if found is None else found.revision


def _section_changes(
    section: str, before: dict[str, Any], after: dict[str, Any], loaded: dict[str, dict[str, Record]]
) -> list[RecordWrite]:
    writes = [
        RecordWrite("put", section, key, _expected(loaded, section, key), value)
        for key, value in after.items()
        if key not in before or before[key] != value
    ]
    removed = sorted(before.keys() - after.keys())
    return writes + [RecordWrite("delete", section, key, _expected(loaded, section, key)) for key in removed]


def _changes(before: dict[str, Any], after: dict[str, Any], loaded: dict[str, dict[str, Record]]) -> list[RecordWrite]:
    """Every record a change wrote, each expecting the revision it was read at, plus the derived name and seat
    indexes."""
    writes: list[RecordWrite] = []
    for name in sorted((before.keys() | after.keys()) - {ARCHIVE_REF, RECORDS_SLUG}):
        if name in SECTIONS:
            writes += _section_changes(name, before.get(name, {}), after.get(name, {}), loaded)
        elif name not in after:
            writes.append(RecordWrite("delete", META, name, _expected(loaded, META, name)))
        elif name not in before or before[name] != after[name]:
            writes.append(RecordWrite("put", META, name, _expected(loaded, META, name), after[name]))
    heads = (_heads(before.get("executions", {})), _heads(after.get("executions", {})))
    seats = (_seat_heads(before.get("executions", {})), _seat_heads(after.get("executions", {})))
    archived = (_heads(before.get(ARCHIVE, {})), _heads(after.get(ARCHIVE, {})))
    return (
        writes
        + _section_changes(BY_NAME, heads[0], heads[1], loaded)
        + _section_changes(BY_SEAT, seats[0], seats[1], loaded)
        + _section_changes(ARCHIVED_NAMES, archived[0], archived[1], loaded)
    )


class Reads(dict[str, Any]):
    """A section handed to a fenced change that remembers the keys the change read, or that it read every key."""

    def __init__(self, values: dict[str, Any]) -> None:
        super().__init__(values)
        self.seen: set[str] = set()
        self.whole = False

    def __getitem__(self, key: str) -> Any:
        self.seen.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.seen.add(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.seen.add(str(key))
        return super().__contains__(key)

    def setdefault(self, key: str, default: Any = None) -> Any:
        self.seen.add(key)
        return super().setdefault(key, default)

    def pop(self, key: str, *default: Any) -> Any:
        self.seen.add(key)
        return super().pop(key, *default)

    def untracked(self, key: str) -> Any:
        """The value under key without counting it as read."""
        return super().get(key)

    def _every(self) -> None:
        self.whole = True

    def __iter__(self) -> Any:
        self._every()
        return super().__iter__()

    def __len__(self) -> int:
        self._every()
        return super().__len__()

    def __reversed__(self) -> Any:
        self._every()
        return super().__reversed__()

    def keys(self) -> Any:
        self._every()
        return super().keys()

    def values(self) -> Any:
        self._every()
        return super().values()

    def items(self) -> Any:
        self._every()
        return super().items()

    def __eq__(self, other: object) -> bool:
        self._every()
        return super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        self._every()
        return super().__ne__(other)

    def copy(self) -> dict[str, Any]:
        self._every()
        return dict(super().items())

    def __copy__(self) -> dict[str, Any]:
        return self.copy()

    def __deepcopy__(self, memo: dict[int, Any]) -> dict[str, Any]:
        return copy.deepcopy(self.copy(), memo)


def _track(doc: dict[str, Any]) -> Reads:
    return Reads({name: Reads(value) if name in SECTIONS and name != ARCHIVE else value for name, value in doc.items()})


def _read_set(doc: Reads) -> dict[str, set[str] | None]:
    """The keys each section's change read, None for a section it read whole; scalars sit under meta."""
    reads: dict[str, set[str] | None] = {
        META: None if doc.whole else {key for key in doc.seen if key not in (*SECTIONS, ARCHIVE_REF, RECORDS_SLUG)}
    }
    for name in SECTIONS:
        section = doc.untracked(name)
        if isinstance(section, Reads):
            reads[name] = None if section.whole else set(section.seen)
    return reads


def _checks(
    reads: dict[str, set[str] | None], loaded: dict[str, dict[str, Record]], writes: list[RecordWrite], fenced: bool
) -> list[RecordWrite]:
    """A revision check for each record the change read but did not write; a fence covers the lease itself."""
    skip = {(write.section, write.key) for write in writes}
    if fenced:
        skip.add((META, "lease"))
    checks: list[RecordWrite] = []
    for section, keys in sorted(reads.items()):
        for key in sorted(loaded.get(section, {}) if keys is None else keys):
            if (section, key) not in skip:
                checks.append(RecordWrite("check", section, key, _expected(loaded, section, key)))
    return checks


def _lease_fence(fence: Any) -> LeaseFence | None:
    if fence is None:
        return None
    if isinstance(fence, int):
        return LeaseFence("", fence, now_ms())
    return LeaseFence(fence.owner, fence.epoch, now_ms())


def _retry(attempt: int) -> None:
    if attempt + 1 < ATTEMPTS:
        time.sleep(uniform(0.001, 0.032))


def _write_records(port: RedisRecords, slug: str, change: Callable[[dict[str, Any]], T], fence: Any) -> T:
    from scripts.swarm.store import SwarmError

    for attempt in range(ATTEMPTS):
        loaded = port.sections(slug, LOADED)
        assembled = _assemble(slug, loaded)
        before = copy.deepcopy(assembled)
        doc = _track(assembled)
        hydrated: dict[str, dict[str, Record]] = {}
        token = HYDRATED.set(hydrated)
        try:
            result = change(doc)
        finally:
            HYDRATED.reset(token)
        reads = _read_set(doc)
        if ARCHIVE in hydrated:
            loaded[ARCHIVE] = hydrated[ARCHIVE]
            before[ARCHIVE] = {key: found.value for key, found in hydrated[ARCHIVE].items()}
        writes = _changes(before, doc, loaded)
        if not writes:
            return result
        writes += _checks(reads, loaded, writes, fence is not None)
        try:
            port.fenced_batch(slug, FencedBatch(tuple(writes), _lease_fence(fence)))
        except RevisionConflict:
            _retry(attempt)
            continue
        except StaleLease as exc:
            raise SwarmError(STALE) from exc
        return result
    raise SwarmError(CONTENTION)


def _record_archive(store: Any, slug: str) -> None:
    rows = RedisRecords(store.redis).sections(slug, (ARCHIVE,))[ARCHIVE]
    hydrated = HYDRATED.get()
    if hydrated is not None:
        hydrated.setdefault(ARCHIVE, rows)


def _archived(store: Any, doc: dict[str, Any], execution_id: str) -> Any:
    if RECORDS_SLUG in doc:
        found = RedisRecords(store.redis).record(doc[RECORDS_SLUG], ARCHIVE, execution_id)
        return None if found is None else found.value
    return _archive_rows(store, doc.get(ARCHIVE_REF, "")).get(execution_id)


def _archive_rows(store: Any, reference: str) -> dict[str, Any]:
    from scripts.swarm.store import SwarmError

    rows: dict[str, Any] = {}
    seen: set[str] = set()
    states = state.for_store(store, BUCKET)
    while reference != "":
        entry = states.get(reference)
        if entry is None:
            raise SwarmError("referenced execution archive is unavailable")
        chunk = json.loads(entry.value)
        for key, row in chunk["rows"].items():
            if key not in seen:
                rows[key] = row
        seen.update(chunk["rows"])
        seen.update(chunk["removed"])
        reference = chunk["parent"]
    return rows


def _save_archive_chunk(store: Any, slug: str, parent: str, rows: dict[str, Any], removed: list[str]) -> str:
    value = _encode({"parent": parent, "rows": rows, "removed": removed})
    reference = f"{slug}:archive:{sha256(value).hexdigest()}"
    states = state.for_store(store, BUCKET)
    try:
        states.create(reference, value)
    except StateConflict:
        entry = states.get(reference)
        if entry is None or entry.value != value:
            raise
    return reference


def hydrate_archive(store: Any, doc: dict[str, Any]) -> None:
    doc["archive"] = {**_archive_rows(store, doc.get("archive_ref", "")), **doc["archive"]}


def execution_row(store: Any, doc: dict[str, Any], execution_id: str) -> dict[str, Any] | None:
    """Finds an execution in the current rows, then the inline archive, then the external archive history."""
    return (
        doc["executions"].get(execution_id) or doc["archive"].get(execution_id) or _archived(store, doc, execution_id)
    )


def _externalize_archive(store: Any, slug: str, doc: dict[str, Any]) -> None:
    if "archive_ref" not in doc:
        return
    reference = doc["archive_ref"]
    previous = _archive_rows(store, reference)
    rows = doc["archive"]
    changed = [key for key, row in rows.items() if key not in previous or previous[key] != row]
    removed = sorted(previous.keys() - rows.keys())
    if removed:
        reference = _save_archive_chunk(store, slug, reference, {}, removed)
    for start in range(0, len(changed), 64):
        batch = {key: rows[key] for key in changed[start : start + 64]}
        reference = _save_archive_chunk(store, slug, reference, batch, [])
    doc["archive_ref"] = reference
    doc["archive"] = {}


def change_with_archive(store: Any, slug: str, doc: dict[str, Any], change: Callable[[dict[str, Any]], T]) -> T:
    hydrate_archive(store, doc)
    result = change(doc)
    _externalize_archive(store, slug, doc)
    return result


def read(store: Any, slug: str) -> dict[str, Any]:
    doc = _decode(_entry(_states(store), store, slug).value)
    if MOVED in doc:
        return _read_records(store, slug)
    hydrate_archive(store, doc)
    return doc


def read_live(store: Any, slug: str) -> dict[str, Any]:
    """The fencing document without the archived executions, which are nearly all of it; execution_row finds one of
    those by itself."""
    doc = _decode(_entry(_states(store), store, slug).value)
    if MOVED in doc:
        return _assemble(slug, RedisRecords(store.redis).sections(slug, LOADED))
    return doc


def read_executions(store: Any, slug: str) -> dict[str, Any]:
    rows = records(store, slug).sections(slug, ("executions",))["executions"]
    return {key: row.value for key, row in rows.items()}


def read_claims(store: Any, slug: str) -> dict[str, Any]:
    """Return the swarm's task claims, read from the claims section alone through the records port."""
    rows = records(store, slug).sections(slug, ("claims",))["claims"]
    return {key: row.value for key, row in rows.items()}


LEASE_CACHE = "lease-cache"


def _lease_cache_key(store: Any, slug: str) -> str:
    return store.key(slug, LEASE_CACHE)


def _cache_lease(store: Any, states: Any, slug: str, doc: dict[str, Any], revision: int) -> None:
    if not isinstance(states, RedisStateStore):
        return
    payload = json.dumps(
        {"revision": revision, "lease": doc["lease"], "epoch": doc["epoch"], "legacy_owner": doc["legacy_owner"]}
    )
    store.redis.set(_lease_cache_key(store, slug), payload)


def read_lease(store: Any, slug: str) -> dict[str, Any] | None:
    states = _states(store)
    if not isinstance(states, RedisStateStore):
        return None
    layout, lease = store.redis.hmget(fence_key(slug, META), LAYOUT, "lease")
    if layout is not None and json.loads(layout)["v"] == RECORDS:
        return {"lease": None if lease is None else json.loads(lease)["v"]}
    raw, revision = store.redis.mget(_lease_cache_key(store, slug), states.revision_key)
    if raw is None or revision is None:
        return None
    cached = json.loads(raw)
    if str(cached["revision"]) != str(revision):
        return None
    return {"lease": cached["lease"]}


def write(store: Any, slug: str, change: Callable[[dict], T], fence: Any = None) -> T:
    from scripts.swarm.store import SwarmError

    states = _states(store)
    for attempt in range(ATTEMPTS):
        entry = _entry(states, store, slug)
        doc = _decode(entry.value)
        if MOVED in doc:
            return _write_records(_port(store), slug, change, fence)
        before = copy.deepcopy(doc)
        result = change(doc)
        if doc["archive"] and "archive_ref" in doc:
            hydrate_archive(store, doc)
            _externalize_archive(store, slug, doc)
        if doc == before:
            return result
        try:
            written = states.update(slug, _encode(doc), entry.revision)
        except StateConflict:
            _retry(attempt)
            continue
        _cache_lease(store, states, slug, doc, written)
        return result
    raise SwarmError(CONTENTION)


def authority_held(store: Any, slug: str, task: str) -> bool:
    port = RedisRecords(store.redis)
    found = (port if port.layout(slug) == RECORDS else WholeDocumentRecords(store)).sections(
        slug, ("claims", "journals")
    )
    return task in found["claims"] or task in found["journals"]


def count(store: Any, slug: str, part: str) -> int:
    entry = state.for_store(store, COUNTERS).get(f"{slug}.{part}")
    return int(store.redis.get(store.key(slug, part)) or 0) if entry is None else int(entry.value)


@apart()
def bump(store: Any, slug: str, part: str) -> None:
    """Counts a refused write outside the document, so a refusal leaves every fenced row untouched."""
    from scripts.swarm.store import SwarmError

    counters = state.for_store(store, COUNTERS)
    key = f"{slug}.{part}"
    for _ in range(ATTEMPTS):
        entry = counters.get(key)
        try:
            if entry is None:
                counters.create(key, str(count(store, slug, part) + 1).encode())
            else:
                counters.update(key, str(int(entry.value) + 1).encode(), entry.revision)
        except StateConflict:
            continue
        return
    raise SwarmError(CONTENTION)


def watch(store: Any, slug: str, pipe: Any) -> None:
    """Makes a Redis transaction abort when any fencing document or a fenced record of the swarm changes; other
    backends have nothing to watch."""
    states = _states(store)
    if isinstance(states, RedisStateStore):
        states.guard(pipe)
        pipe.watch(fence_key(slug, "revision"))


def _replace_in_pages(
    port: RedisRecords, slug: str, restored: dict[str, Any], beside: Callable[[Any], object] | None
) -> None:
    """Writes what restored changes a page at a time: the new rows first, then the deletions, then the lease and the
    other single values. beside goes in the step of each page."""
    from scripts.swarm.store import SwarmError

    for attempt in range(ATTEMPTS):
        loaded = port.sections(slug, (*LOADED, ARCHIVE))
        writes = _changes(_assemble(slug, loaded), restored, loaded)
        writes.sort(key=lambda write: (write.section == META, write.kind == "delete"))
        try:
            for page in batched(writes, NAMES_AT_ONCE):
                port.fenced_batch(slug, FencedBatch(page), beside)
        except RevisionConflict:
            _retry(attempt)
            continue
        return
    raise SwarmError(CONTENTION)


def replace(store: Any, slug: str, saved: dict[str, Any] | None, beside: Callable[[Any], object] | None = None) -> None:
    """Puts back a saved document; a snapshot taken before the document existed is imported from its keys. A restore on
    NATS records gives beside, which goes in the step of each page of a document kept as single records, and runs
    between the read and the write of one kept whole."""
    restored: dict[str, Any] = _legacy(store, slug) if saved is None else {**EMPTY, **saved}
    restored.pop(MOVED, None)
    restored.pop(RECORDS_SLUG, None)
    port = _migrated(store, slug) if beside is not None else None
    if port is not None:
        return _replace_in_pages(port, slug, restored, beside)

    def change(doc: dict[str, Any]) -> Any:
        if beside is not None:
            beside(store.redis)
        records = RECORDS_SLUG in doc
        if records:
            _record_archive(store, slug)
        doc.clear()
        doc.update(restored)
        if records:
            doc.pop(ARCHIVE_REF, None)
        elif ARCHIVE_REF in doc:
            doc[ARCHIVE_REF] = ""
            _externalize_archive(store, slug, doc)

    write(store, slug, change)


def _view(doc: dict[str, Any], section: str) -> dict[str, Any]:
    if section == META:
        return {key: value for key, value in doc.items() if key not in (*SECTIONS, ARCHIVE_REF, RECORDS_SLUG)}
    if section == BY_NAME:
        return _heads(doc["executions"])
    if section == BY_SEAT:
        return _seat_heads(doc["executions"])
    return doc[section]


def _admit(doc: dict[str, Any], revision: int, batch: FencedBatch) -> None:
    fence = batch.lease
    if fence is not None:
        live = doc["lease"]
        if (
            not live
            or (fence.owner and live["owner"] != fence.owner)
            or live["epoch"] != fence.epoch
            or live["expires_at"] <= fence.now_ms
        ):
            raise StaleLease(STALE)
    for write in batch.writes:
        found = revision if write.key in _view(doc, write.section) else 0
        if write.expected != BLIND and write.expected != found:
            raise RevisionConflict(f"fenced record {write.section}/{write.key} is not at revision {write.expected}")


def _apply(doc: dict[str, Any], write: RecordWrite) -> None:
    if write.kind == "check" or write.section in (BY_NAME, BY_SEAT):
        return
    target = doc if write.section == META else doc[write.section]
    if write.kind == "put":
        target[write.key] = write.value
    else:
        target.pop(write.key, None)


class WholeDocumentRecords:
    """The records port over the whole fencing document, for bus deployments and swarms not yet migrated."""

    def __init__(self, store: Any) -> None:
        self.store = store

    def layout(self, slug: str) -> str:
        return DOCUMENT

    def sections(self, slug: str, names: Sequence[str]) -> dict[str, dict[str, Record]]:
        states = _states(self.store)
        entry = (
            states.get_projection(slug)
            if isinstance(states, RedisStateStore) and set(names) <= {"executions", BY_NAME}
            else None
        )
        if entry is None:
            entry = _entry(states, self.store, slug)
            doc = _decode(entry.value)
        else:
            doc = {"executions": json.loads(entry.value)}
        if ARCHIVE in names:
            hydrate_archive(self.store, doc)
        return {name: {key: Record(entry.revision, value) for key, value in _view(doc, name).items()} for name in names}

    def record(self, slug: str, section: str, key: str) -> Record | None:
        return self.sections(slug, (section,))[section].get(key)

    def fenced_batch(self, slug: str, batch: FencedBatch) -> int:
        """Checks the lease fence and every expected revision against the document, then writes it whole."""
        states = _states(self.store)
        entry = _entry(states, self.store, slug)
        doc = _decode(entry.value)
        archived = any(write.section == ARCHIVE for write in batch.writes)
        if archived:
            hydrate_archive(self.store, doc)
        _admit(doc, entry.revision, batch)
        for write in batch.writes:
            _apply(doc, write)
        if archived:
            _externalize_archive(self.store, slug, doc)
        try:
            written = states.update(slug, _encode(doc), entry.revision)
        except StateConflict as exc:
            raise RevisionConflict(str(exc)) from exc
        _cache_lease(self.store, states, slug, doc, written)
        return written


def records(store: Any, slug: str) -> Records:
    """The swarm's fenced records: per record Redis keys once migrated, else the whole document behind the same port."""
    return _migrated(store, slug) or WholeDocumentRecords(store)


def listed_row(store: Any, slug: str, name: str, execution_id: str) -> tuple[bool, Any]:
    """Whether the agent list holds the name, and the execution's row, None once it is archived: one request for a swarm
    on per record keys."""
    port = RedisRecords(store.redis)
    with store.redis.pipeline(transaction=False) as pipe:
        pipe.hexists(store.key(slug, "agents"), name)
        pipe.hget(port.key(slug, META), LAYOUT)
        pipe.hget(port.key(slug, "executions"), execution_id)
        listed, layout, raw = pipe.execute()
    if state.backend() == "redis" and layout is not None and json.loads(layout)["v"] == RECORDS:
        return bool(listed), json.loads(raw)["v"] if raw is not None else None
    found = WholeDocumentRecords(store).record(slug, "executions", execution_id)
    return bool(listed), found.value if found is not None else None


def _index_archive(port: RedisRecords, slug: str) -> set[str]:
    rows = port.sections(slug, (ARCHIVE,))[ARCHIVE]
    heads = _heads({key: row.value for key, row in rows.items()})
    writes = [RecordWrite("put", ARCHIVED_NAMES, name, BLIND, key) for name, key in heads.items()]
    for page in batched(writes, NAMES_AT_ONCE):
        port.fenced_batch(slug, FencedBatch(page))
    port.fenced_batch(slug, FencedBatch((RecordWrite("put", ARCHIVED_NAMES, INDEXED, BLIND),)))
    return set(heads)


def archived_name(store: Any, slug: str, name: str) -> bool:
    """Whether an archived execution carries the name: one index read once migrated, built once from the archive."""
    port = _migrated(store, slug)
    if port is None:
        rows = WholeDocumentRecords(store).sections(slug, (ARCHIVE,))[ARCHIVE]
        return any(cast(dict[str, Any], row.value)["name"] == name for row in rows.values())
    found, indexed = port.redis.hmget(port.key(slug, ARCHIVED_NAMES), name, INDEXED)
    if found is not None:
        return True
    return indexed is None and name in _index_archive(port, slug)


def archived_lives(store: Any, slug: str, name: str, started_at: Any) -> list[dict[str, Any]]:
    """The archived executions of name that began at started_at, the newest last. The index names the newest one of a
    name, so the whole archive is read only for an older one, or while there is no index."""

    def wanted(row: dict[str, Any]) -> bool:
        return (row["name"], row.get("started_at")) == (name, started_at)

    if (port := _migrated(store, slug)) is not None:
        head = port.record(slug, ARCHIVED_NAMES, name)
        if head is None and port.record(slug, ARCHIVED_NAMES, INDEXED) is not None:
            return []
        newest = port.record(slug, ARCHIVE, cast(str, head.value)) if head is not None else None
        if newest is not None and wanted(cast(dict[str, Any], newest.value)):
            return [cast(dict[str, Any], newest.value)]
    rows = records(store, slug).sections(slug, (ARCHIVE,))[ARCHIVE].values()
    lives = [found for row in rows if wanted(found := cast(dict[str, Any], row.value))]
    return sorted(lives, key=lambda row: (row["seat"], row["generation"]))


def newest_rows(store: Any, slug: str, names: Iterable[str]) -> list[dict[str, Any]]:
    """The newest execution of each of names that has one, live or archived. Once migrated each comes from the indexes
    by name; the whole archive is read only while it has no index."""
    if not (wanted := dict.fromkeys(filter(None, names))):
        return []
    port = _migrated(store, slug)
    if port is None or port.record(slug, ARCHIVED_NAMES, INDEXED) is None:
        held = records(store, slug).sections(slug, ("executions", ARCHIVE))
        rows = [cast(dict[str, Any], row.value) for section in held.values() for row in section.values()]
        heads: dict[str, dict[str, Any]] = {}
        for row in sorted(rows, key=lambda row: row["generation"]):
            heads[row["name"]] = row
        return [heads[name] for name in wanted if name in heads]
    found: list[dict[str, Any]] = []
    for name in wanted:
        for index, section in ((BY_NAME, "executions"), (ARCHIVED_NAMES, ARCHIVE)):
            head = port.record(slug, index, name)
            row = port.record(slug, section, cast(str, head.value)) if head is not None else None
            if row is not None:
                found.append(cast(dict[str, Any], row.value))
                break
    return found


def head_rows(store: Any, slug: str, index: str, keys: Collection[str]) -> dict[str, dict[str, Any]]:
    """The current execution that index, BY_NAME or BY_SEAT, holds for each of keys, without one that has none. A swarm
    not yet on per record keys has its one document read once."""
    if not keys:
        return {}
    port = records(store, slug)
    if isinstance(port, WholeDocumentRecords):
        held = port.sections(slug, (index, "executions"))
        heads = {key: held[index].get(key) for key in keys}
        rows = {key: held["executions"].get(cast(str, head.value)) for key, head in heads.items() if head}
    else:
        heads = {key: port.record(slug, index, key) for key in keys}
        rows = {key: port.record(slug, "executions", cast(str, head.value)) for key, head in heads.items() if head}
    return {key: cast(dict[str, Any], row.value) for key, row in rows.items() if row}


def migrate_records(store: Any, slug: str, *, writers_upgraded: bool = False) -> int:
    """Moves the fencing document onto per record keys once every live reader and writer has both layouts.

    The same transaction rewrites the document, so a write that read it before the move retries onto the records.
    """
    from scripts.swarm.store import SwarmError

    if not writers_upgraded:
        raise SwarmError("upgrade every live fencing reader and writer before migrating to per record keys")
    if state.backend() != "redis":
        raise SwarmError("per record fencing keys need the Redis state backend")
    port = _port(store)
    states = RedisStateStore(store.redis, BUCKET)
    empty: dict[str, dict[str, Record]] = {name: {} for name in (*LOADED, ARCHIVE)}

    def plan(pipe: Any) -> tuple[Callable[[Any], object], FencedBatch] | None:
        if port.layout(slug) == RECORDS:
            return None
        entry = _entry(states, store, slug)
        current = int(pipe.get(states.revision_key))
        doc = _decode(entry.value)
        hydrate_archive(store, doc)
        writes = _changes(EMPTY, doc, empty)
        writes.append(RecordWrite("put", ARCHIVED_NAMES, INDEXED, 0))
        writes.append(RecordWrite("put", META, LAYOUT, 0, RECORDS))
        moved = _encode({**json.loads(entry.value), MOVED: RECORDS})
        return (lambda staged: states.queue_write(staged, slug, moved, current)), FencedBatch(tuple(writes))

    _entry(states, store, slug)
    for _ in range(ATTEMPTS):
        written = port.move(slug, (states.watch_key, states.revision_key), plan)
        if written is not None:
            return written
    raise SwarmError(CONTENTION)
