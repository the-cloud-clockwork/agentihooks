"""Versioned Codex transport side record, one per swarm execution, beside the strict execution registry."""

import contextlib
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

SCHEMA_VERSION = 1
TRANSPORT = "codex_app_server"
STARTING, CONNECTED, FAILED, EXITED, DEGRADED = "starting", "connected", "failed", "exited", "degraded"
STOOD_DOWN = "stood_down"
SERVER_DIED = "server_died"
RECORDS, ENDPOINTS, OPENINGS = "codex-transport", "codex-endpoints", "codex-openings"
VIEWERS = "codex-viewers"
PUBLISHING = "execution-publishing"
RESERVE_ATTEMPTS = 5
SWEPT_AT_ONCE = 200
HOME_RECLAIM_MS = 86_400_000
IDENTITY = ("execution_id", "execution_generation", "seat", "agent_name", "task_id", "endpoint_ref", "transport")


class BindingError(RuntimeError):
    pass


class MissingRecord(BindingError):
    pass


@dataclass(frozen=True)
class TransportRecord:
    execution_id: str
    execution_generation: int
    seat: str
    agent_name: str
    task_id: str
    endpoint_ref: str
    schema_version: int = SCHEMA_VERSION
    seat_generation: int = 0
    transport: str = TRANSPORT
    server_pid: int = 0
    server_start_identity: int = 0
    host_id: str = ""
    thread_id: str = ""
    session_id: str = ""
    active_turn_id: str = ""
    account: str = ""
    profile: str = ""
    bundle_revision: str = ""
    model: str = ""
    effort: str = ""
    bridge_owner: str = ""
    bridge_epoch: int = 0
    lease_expires_at: int = 0
    state: str = STARTING
    last_transport_activity: int = 0
    last_reconcile_at: int = 0
    last_error_class: str = ""
    pending_request: str = ""


def decode(raw: str) -> TransportRecord:
    row = json.loads(raw)
    if row.get("schema_version") != SCHEMA_VERSION:
        raise BindingError("unsupported transport record version")
    return TransportRecord(**row)


def readable(raw: str) -> TransportRecord | None:
    try:
        return decode(raw)
    except (BindingError, ValueError, TypeError, AttributeError):
        return None


def _finished_with(record: TransportRecord, now_ms: int) -> bool:
    """Whether the launch is known to have ended and nothing reads its row again. The host of a server found dead still
    finds the runtime home to reclaim through the row, so that row waits HOME_RECLAIM_MS."""
    if record.state == FAILED and record.last_error_class == SERVER_DIED:
        return now_ms - record.last_transport_activity > HOME_RECLAIM_MS
    return record.state in {EXITED, FAILED}


def transport_records() -> list[str] | None:
    """The raw transport record of each execution that still holds its endpoint, in every swarm; None while no store is
    configured. An ended execution gave its endpoint back, so its record is not read."""
    from scripts.swarm.store import RedisStore, shared_client

    redis = shared_client()
    if redis is None:
        return None
    store = RedisStore(redis)
    return [raw for slug in store.slugs() for raw in held_records(store, slug)]


def held_records(store: "RedisStore", slug: str) -> list[str]:
    """The raw transport record of each execution of one swarm that still holds its endpoint."""
    holders = sorted(set(store.redis.hvals(store.key(slug, ENDPOINTS))))
    return list(filter(None, store.redis.hmget(store.key(slug, RECORDS), holders))) if holders else []


def quiet_since(record: TransportRecord, before_ms: int) -> bool:
    """Whether the record of a named machine has not ended and its transport did nothing since before_ms."""
    return record.state not in {EXITED, FAILED} and bool(record.host_id) and record.last_transport_activity < before_ms


def live_machines(hives: Iterable[Mapping[str, Any]], now_ms: int) -> set[str]:
    from scripts.hive import registry

    return {member for hive in hives for member in registry.live_members(hive, now_ms)}


class BindingStore:
    def __init__(self, store: "RedisStore") -> None:
        self.store = store
        self.redis = store.redis

    def reserve(self, slug: str, record: TransportRecord) -> TransportRecord:
        from scripts.storage.errors import Changed

        records, endpoints = self.store.key(slug, RECORDS), self.store.key(slug, ENDPOINTS)
        record = replace(record, state=STARTING)
        for _ in range(RESERVE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(records, endpoints)
                    if pipe.hexists(records, record.execution_id):
                        raise BindingError("duplicate launch: the execution already has a transport record")
                    if pipe.hget(endpoints, record.endpoint_ref):
                        raise BindingError("the endpoint already belongs to another execution")
                    pipe.multi()
                    pipe.hset(records, record.execution_id, json.dumps(asdict(record)))
                    pipe.hset(endpoints, record.endpoint_ref, record.execution_id)
                    pipe.execute()
                    return record
                except Changed:
                    continue
        raise BindingError("a concurrent launch changed the transport records; this launch was refused")

    def get(self, slug: str, execution_id: str) -> TransportRecord | None:
        raw = self.redis.hget(self.store.key(slug, RECORDS), execution_id)
        return decode(raw) if raw else None

    def put(self, slug: str, record: TransportRecord) -> None:
        current = self.get(slug, record.execution_id)
        if current is None:
            raise MissingRecord("no transport record for this execution")
        if any(getattr(current, field) != getattr(record, field) for field in IDENTITY):
            raise BindingError("transport record identity is immutable")
        self.redis.hset(self.store.key(slug, RECORDS), record.execution_id, json.dumps(asdict(record)))

    def release(self, slug: str, record: TransportRecord) -> None:
        from scripts.inbox.receipts import transact

        endpoints = self.store.key(slug, ENDPOINTS)
        publishing = self.store.key(slug, PUBLISHING)

        def release(pipe):
            pipe.watch(endpoints, publishing, self.store.key(slug, RECORDS))
            endpoint = pipe.hget(endpoints, record.endpoint_ref)
            held = pipe.hget(publishing, record.seat)
            current = self.get(slug, record.execution_id)
            pipe.multi()
            if endpoint == record.execution_id:
                pipe.hdel(endpoints, record.endpoint_ref)
            if held == record.execution_id and (current is None or current.state in {EXITED, FAILED}):
                pipe.hdel(publishing, record.seat)

        transact(self.redis, release)

    def end(self, slug: str, record: TransportRecord) -> None:
        """Write the ended record and free its claims; the row may be gone already, with the agent that carried it."""
        with contextlib.suppress(MissingRecord):
            self.put(slug, record)
        self.release(slug, record)

    def forget_exited(self, slug: str, execution_ids: Collection[str]) -> None:
        """Delete the rows of these executions that exited. A failed one stays for sweep_ended, so that a viewer still
        attaching reads its error."""
        if not execution_ids:
            return
        rows = self.redis.hmget(self.store.key(slug, RECORDS), sorted(execution_ids))
        self._forget(slug, [record for raw in rows if raw and (record := readable(raw)) and record.state == EXITED])

    def sweep_ended(self, slug: str, now_ms: int) -> int:
        """Delete up to SWEPT_AT_ONCE rows of ended launches that no listed agent carries, and return how many. A launch
        on a machine that is gone counts as ended."""
        records = [record for raw in self.redis.hvals(self.store.key(slug, RECORDS)) if (record := readable(raw))]
        gone = self._on_gone_machines(records, now_ms)
        ended = [record for record in records if _finished_with(record, now_ms)] + gone
        if not ended:
            return 0
        listed = self.store.listed(slug)
        chosen = [record for record in ended if record.agent_name not in listed][:SWEPT_AT_ONCE]
        for record in chosen:
            if record in gone:
                with contextlib.suppress(MissingRecord):
                    self.put(slug, replace(record, state=FAILED, active_turn_id="", last_error_class=SERVER_DIED))
        return self._forget(slug, chosen, defer_contended=True)

    def _on_gone_machines(self, records: list[TransportRecord], now_ms: int) -> list[TransportRecord]:
        """The records quiet for HOME_RECLAIM_MS whose machine is in no live hive; none while no hive is live."""
        from scripts.hive import registry

        quiet = [record for record in records if quiet_since(record, now_ms - HOME_RECLAIM_MS)]
        live = live_machines(registry.hives(self.redis), now_ms) if quiet else set[str]()
        return [record for record in quiet if record.host_id not in live] if live else []

    def _forget(self, slug: str, records: list[TransportRecord], *, defer_contended: bool = False) -> int:
        from scripts.inbox.receipts import InboxContention

        if not records:
            return 0
        claims = (self.redis.hvals(self.store.key(slug, part)) for part in (ENDPOINTS, PUBLISHING))
        holders = {holder for held in claims for holder in held}
        forgotten = []
        for record in records:
            try:
                if record.execution_id in holders:
                    self.release(slug, record)
            except InboxContention:
                if not defer_contended:
                    raise
                continue
            forgotten.append(record.execution_id)
        if forgotten:
            self.redis.hdel(self.store.key(slug, RECORDS), *forgotten)
        return len(forgotten)

    def settle_dead(self, slug: str, record: TransportRecord) -> TransportRecord:
        """Move a record whose server died to failed and free its endpoint and publishing claim."""
        ended = replace(record, state=FAILED, active_turn_id="", last_error_class=SERVER_DIED)
        self.end(slug, ended)
        return ended

    def claim_opening(self, slug: str, execution_id: str, at: int) -> bool:
        return bool(self.redis.hsetnx(self.store.key(slug, OPENINGS), execution_id, at))

    def add_viewer(self, slug: str, execution_id: str, pane_id: str, terminal_id: str) -> None:
        self.redis.hset(self.store.key(slug, VIEWERS), pane_id, json.dumps([execution_id, terminal_id]))

    def viewers(self, slug: str, execution_id: str) -> dict[str, str]:
        rows = {pane: json.loads(raw) for pane, raw in self.redis.hgetall(self.store.key(slug, VIEWERS)).items()}
        return {pane: terminal for pane, (owner, terminal) in sorted(rows.items()) if owner == execution_id}

    def viewer_executions(self, slug: str, panes: dict[str, str]) -> dict[str, str]:
        if not panes:
            return {}
        found: dict[str, str] = {}
        for pane, raw in zip(panes, self.redis.hmget(self.store.key(slug, VIEWERS), list(panes)), strict=True):
            if raw:
                execution, terminal = json.loads(raw)
                if terminal and terminal == panes[pane]:
                    found[pane] = execution
        return found

    def viewer_records(self, slug: str, panes: dict[str, str]) -> list[TransportRecord]:
        executions = set(self.viewer_executions(slug, panes).values())
        if not executions:
            return []
        return [decode(raw) for raw in self.redis.hmget(self.store.key(slug, RECORDS), sorted(executions)) if raw]

    def forget_viewers(self, slug: str, panes: list[str]) -> None:
        if panes:
            self.redis.hdel(self.store.key(slug, VIEWERS), *panes)
