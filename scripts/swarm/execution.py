from __future__ import annotations

import json
import threading
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any, NoReturn, cast
from uuid import uuid4

from scripts.inbox.seats import is_seat
from scripts.swarm import fencing, timing

IMMUTABLE = ("execution_id", "generation", "name", "lane", "task", "seat", "started_at", "runtime_backend", "transport")
EXECUTION_FIELDS = ("execution_id", "generation", "runtime_backend", "runtime_target")
LAUNCH_DETAILS = ("hive", "member", "transport", "remote_control")
PROJECTION_OMITTED = (*EXECUTION_FIELDS, *LAUNCH_DETAILS, "desired_route_kind")
LAUNCH_BINDING = (
    "runtime_target",
    "pane_id",
    "account",
    "model",
    "effort",
    "profile_decision",
    "launched_at",
    "launch_timings",
    "overlays",
)
LAUNCH_DECISION = ("harness", "profile", "account", "model", "effort", "overlays", "profile_decision", "launch_timings")
LAUNCH_RECORD = ("pane_id", "member", "launched_at", "conversation_id", "overlays")
RELAUNCH_RECORD = (
    *LAUNCH_RECORD,
    "harness",
    "profile",
    "account",
    "model",
    "effort",
    "profile_decision",
    "model_source",
    "model_confidence",
    "placement",
    "choice",
    "launch_timings",
    "route_kind",
    "remote_control",
    "desired_route_kind",
)
WRITES: dict[str, threading.RLock] = {}


def _writes(slug: str) -> threading.RLock:
    return WRITES.setdefault(slug, threading.RLock())


if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord, RedisStore
    from scripts.swarm.tick import Runtime


def _record(row: dict) -> AgentRecord:
    from scripts.swarm.store import AgentRecord

    return AgentRecord(**row)


def _listed(row: dict[str, Any], head: dict[str, Any] | None, desired: str | None) -> AgentRecord:
    """An agent's row of the list with what its newest execution holds in place of it."""
    if head is not None:
        row = {key: value for key, value in row.items() if key not in LAUNCH_DETAILS}
        row.update({field: head[field] for field in (*EXECUTION_FIELDS, *LAUNCH_DETAILS) if field in head})
    row["desired_route_kind"] = desired or (head or {}).get("desired_route_kind", "")
    return _record(row)


def records_of(doc: dict) -> list[AgentRecord]:
    rows = {}
    for section in ("executions", "archive"):
        for row in doc[section].values():
            rows.setdefault(row["execution_id"], _record(row))
    return sorted(rows.values(), key=lambda a: (a.seat, a.generation))


def occupants_of(doc: dict) -> dict[str, AgentRecord]:
    heads = latest(doc["executions"].values(), "seat")
    return {seat: _record(heads[seat]) for seat in sorted(heads)}


def latest(rows: Iterable[dict], by: str) -> dict:
    found: dict = {}
    for row in rows:
        previous = found.get(row[by])
        if previous is None or row["generation"] > previous["generation"]:
            found[row[by]] = row
        elif by == "seat" and row["generation"] == previous["generation"]:
            found[row[by]] = row
    return found


TERMINAL_STATES = ("ended", "finished")
UNLAUNCHED_STATES = ("starting", "launching")
ARCHIVED_AT_ONCE = 100


def _archivable(row: dict) -> bool:
    return (
        isinstance(row.get("name"), str)
        and isinstance(row.get("seat"), str)
        and isinstance(row.get("generation"), int | float)
    )


def _stale(row: dict[str, Any], head: dict[str, Any], newest: dict[str, Any], listed: set[str]) -> bool:
    current = row["generation"] >= head["generation"] and row["name"] in listed
    if row.get("state") in TERMINAL_STATES:
        return not current and not (row["name"] in listed and newest is row)
    return row["generation"] < head["generation"] and row["name"] not in listed


def _task_at(raw: str | None, seat: str) -> str | None:
    """The task of an agent's stored row, None once the agent finished, ended, left or changed seat."""
    if raw is None:
        return None
    agent = _record(json.loads(raw))
    return None if agent.state in TERMINAL_STATES or (seat and agent.seat != seat) else agent.task


class ExecutionRegistry:
    def __init__(self, store: RedisStore) -> None:
        self.store = store

    def conflict(self, slug: str, message: str) -> NoReturn:
        from scripts.swarm.store import IdentityConflict

        fencing.bump(self.store, slug, fencing.IDENTITY_CONFLICTS)
        raise IdentityConflict(message)

    def _fenced(self, slug: str, change: Callable[[dict[str, Any]], Any]) -> Any:
        from scripts.swarm import lease

        return lease.fenced(self.store, slug, lease.EPOCH.get(), change)

    def _project(self, slug: str, names: tuple[str, ...], *args: Any, **kwargs: Any) -> None:
        """Projects a committed placement; a failed projection drops its hosts so readers use the registry."""
        try:
            self.store.project_agent(slug, *args, **kwargs)
        except BaseException:
            self.store.forget_hosts(slug, *names)
            raise

    def _row(self, slug: str, written: AgentRecord, listed_only: bool = False) -> AgentRecord | None:
        """The record the agent's list row takes, the one its execution holds now; None when the list no longer holds the
        agent and ``listed_only``, a later write or its archived execution says not to list it again."""
        listed, row = fencing.listed_row(self.store, slug, written.name, written.execution_id)
        latest = row == json.loads(json.dumps(written.row()))
        if not listed and (listed_only or not latest):
            return None
        return written if latest or row is None else _record(row)

    def records(self, slug: str) -> list[AgentRecord]:
        loaded = fencing.records(self.store, slug).sections(slug, ("executions", "archive"))
        return records_of({section: {key: row.value for key, row in rows.items()} for section, rows in loaded.items()})

    def live(self, slug: str) -> list[AgentRecord]:
        """Every execution that is not archived."""
        return records_of({"executions": fencing.read_executions(self.store, slug), "archive": {}})

    def newest(self, slug: str, names: Iterable[str]) -> list[AgentRecord]:
        """The newest execution of each of names, live or archived."""
        return [_record(row) for row in fencing.newest_rows(self.store, slug, names)]

    def occupants(self, slug: str) -> dict[str, AgentRecord]:
        rows = fencing.records(self.store, slug).sections(slug, ("executions",))["executions"]
        return occupants_of({"executions": {key: row.value for key, row in rows.items()}})

    def named(self, slug: str, name: str) -> bool:
        """Whether a current execution carries the name: the one read a legacy write repeats inside its watch."""
        return fencing.records(self.store, slug).record(slug, fencing.BY_NAME, name) is not None

    def managed(self, slug: str, name: str) -> bool:
        return self.named(slug, name) or fencing.archived_name(self.store, slug, name)

    def archive(self, slug: str) -> int:
        """Move the rows no live reader returns to the archive, a page at a time, because one step on NATS records holds
        a limited number of changes."""
        moved, more = 0, True
        while more:
            count, more = self._archive_page(slug, self.store.listed(slug))
            moved += count
        return moved

    def _archive_page(self, slug: str, listed: set[str]) -> tuple[int, bool]:
        """How many rows one page moved, and whether more are left. The oldest generations go first, because a row may be
        stale only through a newer one."""

        def move(doc: dict[str, Any]) -> Any:
            rows = {key: row for key, row in doc["executions"].items() if _archivable(row)}
            heads: dict[str, dict[str, Any]] = latest(rows.values(), "seat")
            named: dict[str, dict[str, Any]] = latest(rows.values(), "name")
            found = [key for key, row in rows.items() if _stale(row, heads[row["seat"]], named[row["name"]], listed)]
            old = sorted(found, key=lambda key: rows[key]["generation"])[:ARCHIVED_AT_ONCE]
            current = doc["executions"].keys() - set(old)
            stale = [
                key
                for key, intent in doc["intents"].items()
                if intent.get("execution_id") == key and key not in current
            ]
            for key in old:
                doc["archive"][key] = doc["executions"].pop(key)
            for key in stale[:ARCHIVED_AT_ONCE]:
                doc["intents"].pop(key)
            for row in doc["archive"].values():
                row.get("profile_decision", {}).get("validation", {}).pop("source_blobs", None)
            return len(old), len(found) > len(old) or len(stale) > ARCHIVED_AT_ONCE

        return self._fenced(slug, move)

    def hive(self, slug: str, name: str) -> str:
        if name not in self.store.listed(slug):
            return ""
        port = fencing.records(self.store, slug)
        head = port.record(slug, "by-name", name)
        row = port.record(slug, "executions", cast(str, head.value)) if head is not None else None
        hive = cast(dict[str, Any], row.value).get("hive") if row is not None else None
        return hive if isinstance(hive, str) else ""

    def agents(self, slug: str) -> list[AgentRecord]:
        projections, desired = self.store.projections(slug)
        rows = fencing.read_executions(self.store, slug)
        attempts = [row for row in rows.values() if row["name"] in projections]
        heads = latest(attempts, "name")
        return [_listed(row, heads.get(name), desired.get(name)) for name, row in sorted(projections.items())]

    def agents_named(self, slug: str, names: Iterable[str]) -> list[AgentRecord]:
        """The rows ``agents`` lists for names, each read by its name and never the whole list."""
        wanted = sorted({*names} - {""})
        if not wanted:
            return []
        redis: Any = self.store.redis
        with redis.pipeline(transaction=False) as pipe:
            pipe.hmget(self.store.key(slug, "agents"), wanted)
            pipe.hmget(self.store.key(slug, "desired-routes"), wanted)
            rows, routes = pipe.execute()
        projections = {name: json.loads(raw) for name, raw in zip(wanted, rows, strict=True) if raw}
        desired = dict(zip(wanted, routes, strict=True))
        heads = fencing.head_rows(self.store, slug, fencing.BY_NAME, projections)
        return [_listed(row, heads.get(name), desired[name]) for name, row in projections.items()]

    def current_task(self, slug: str, name: str, seat: str = "") -> str | None:
        """The task of the agent as its own row holds it now, None once it finished, ended, left or changed seat."""
        redis: Any = self.store.redis
        return _task_at(redis.hget(self.store.key(slug, "agents"), name), seat)

    def current_tasks(self, slug: str, seats: dict[str, str]) -> dict[str, str | None]:
        """``current_task`` of each agent at the seat it maps to, read together."""
        if not seats:
            return {}
        redis: Any = self.store.redis
        rows = redis.hmget(self.store.key(slug, "agents"), list(seats))
        return {name: _task_at(raw, seat) for (name, seat), raw in zip(seats.items(), rows, strict=True)}

    def put(self, slug: str, agent: AgentRecord) -> None:
        managed = _has_identity(agent) or self.managed(slug, agent.name)
        if managed:
            port = fencing.records(self.store, slug)
            if not isinstance(port, fencing.WholeDocumentRecords) and self._unchanged(slug, agent, port):
                return
        with _writes(slug):
            timing.timed(self._put, slug, agent, managed)

    def observe(self, slug: str, before: AgentRecord, after: AgentRecord) -> AgentRecord:
        if not (_has_identity(before) or self.managed(slug, before.name)):
            if self.store.project_legacy(slug, after, lambda: self.managed(slug, before.name), before=before):
                return self.agents_named(slug, [before.name])[0]
        self.validate(slug, before)

        def change(doc: dict[str, Any]) -> tuple[AgentRecord, AgentRecord]:
            current = occupants_of(doc).get(before.seat)
            if current is None or any(getattr(before, field) != getattr(current, field) for field in IMMUTABLE):
                self.conflict(slug, "stale or changed execution identity")
            if current.state in TERMINAL_STATES:
                return current, current
            written = self._land(slug, doc, current, with_observation(current, before, after))
            return written, current

        with _writes(slug):
            written, current = self._fenced(slug, change)
            if written != current:
                self._project(slug, (written.name,), written, current, latest=partial(self._row, slug, written))
            return written

    def _unchanged(self, slug: str, agent: AgentRecord, port: fencing.Records) -> bool:
        if _invalid(slug, agent):
            return False
        from scripts.swarm import lease
        from scripts.swarm.store import SwarmError

        if (held := lease.EPOCH.get()) is not None and lease.stale(self.store, slug, held):
            raise SwarmError(lease.STALE)
        head = port.record(slug, fencing.BY_SEAT, agent.seat)
        if head is None or head.value != agent.execution_id:
            return False
        row = port.record(slug, "executions", agent.execution_id)
        if row is None:
            return False
        current = _record(cast(dict[str, Any], row.value))
        if any(getattr(agent, field) != getattr(current, field) for field in IMMUTABLE):
            return False
        written, conflict = _resolve(current, agent)
        if conflict or cast(dict[str, Any], written.runtime_target).get("pod_uid"):
            return False
        if written != current or _read_before_launch(current, agent):
            return False
        checked_head = port.record(slug, fencing.BY_SEAT, agent.seat)
        checked_row = port.record(slug, "executions", agent.execution_id)
        return not (
            checked_head is None
            or checked_head.revision != head.revision
            or checked_row is None
            or checked_row.revision != row.revision
            or (held is not None and lease.stale(self.store, slug, held))
        )

    def _put(self, slug: str, agent: AgentRecord, managed: bool) -> None:
        if managed or not self.store.project_legacy(slug, agent, lambda: self.named(slug, agent.name)):
            self.update(slug, agent)

    def get(self, slug: str, execution_id: str) -> AgentRecord:
        found = self.find(slug, execution_id)
        if found is None:
            self.conflict(slug, "unknown execution identity; display labels cannot identify attempts")
        return found

    def find(self, slug: str, execution_id: str) -> AgentRecord | None:
        port = fencing.records(self.store, slug)
        row = port.record(slug, "executions", execution_id) or port.record(slug, "archive", execution_id)
        return _record(cast(dict[str, Any], row.value)) if row is not None else None

    def found(self, slug: str, execution_ids: Collection[str]) -> dict[str, AgentRecord]:
        """The executions with these ids, current or archived: looked up one by one, or from one read of the whole
        document while the swarm is not on per record keys."""
        if not execution_ids:
            return {}
        if isinstance(fencing.records(self.store, slug), fencing.WholeDocumentRecords):
            return {agent.execution_id: agent for agent in self.records(slug) if agent.execution_id in execution_ids}
        looked = (self.find(slug, execution_id) for execution_id in sorted(execution_ids))
        return {agent.execution_id: agent for agent in looked if agent is not None}

    def validate(self, slug: str, agent: AgentRecord) -> None:
        if agent.runtime_backend not in ("local", "kubernetes"):
            self.conflict(slug, "unsupported runtime backend")
        if not is_seat(agent.seat) or not agent.seat.endswith(f"@{slug}"):
            self.conflict(slug, "execution seat does not belong to the swarm")
        _validate_target(agent.runtime_backend, agent.runtime_target, lambda message: self.conflict(slug, message))

    def start(self, slug: str, agent: AgentRecord, previous_execution_id: str) -> AgentRecord:
        with _writes(slug):
            return self._start(slug, agent, previous_execution_id)

    def _start(self, slug: str, agent: AgentRecord, previous_execution_id: str) -> AgentRecord:
        from scripts.swarm import lease
        from scripts.swarm.store import SwarmError

        agent = replace(agent, name=self.store.names.resolve(agent.name))
        if not self.store.names.entry(agent.name) or self.store.names.slug_of(agent.name) != slug:
            self.conflict(slug, "execution requires a registered canonical agent name")
        if agent.execution_id or agent.generation:
            self.conflict(slug, "new execution identity and generation must be allocated by the store")
        self.validate(slug, agent)
        if self.store.publication(slug, agent.seat):
            raise SwarmError("current execution publication is in flight; retry after it finishes")
        epoch = lease.EPOCH.get()

        def admit(doc: dict[str, Any]) -> Any:
            previous = occupants_of(doc).get(agent.seat)
            if (previous.execution_id if previous else "") != previous_execution_id:
                self.conflict(slug, "replacement does not match the current execution")
            rows = records_of(doc)
            if any(row.name == agent.name and row.seat != agent.seat for row in rows):
                self.conflict(slug, "canonical agent already belongs to another execution seat")
            self.check_uid(slug, agent, doc)
            current = replace(
                agent, execution_id=f"exe-{uuid4().hex}", generation=previous.generation + 1 if previous else 1
            )
            if current.execution_id in doc["executions"]:
                self.conflict(slug, "execution identity already exists")
            doc["executions"][current.execution_id] = current.row()
            if epoch is not None:
                doc["intents"][current.execution_id] = {
                    "execution_id": current.execution_id,
                    "generation": current.generation,
                    "controller_epoch": epoch,
                }
            return current, previous

        current, previous = self._fenced(slug, admit)
        removed = previous.name if previous and previous.state != "finished" and previous.name != current.name else ""
        self._project(slug, (current.name, *((previous.name,) if previous else ())), current, removed=removed)
        return current

    def check_uid(self, slug: str, agent: AgentRecord, doc: dict[str, Any]) -> None:
        uid = agent.runtime_target.get("pod_uid")
        if uid and any(
            row.execution_id != agent.execution_id and row.runtime_target.get("pod_uid") == uid
            for row in records_of(doc)
        ):
            self.conflict(slug, "Pod UID already belongs to another execution")

    def update(self, slug: str, agent: AgentRecord) -> None:
        with _writes(slug):
            timing.timed(self._update, slug, agent)

    def _update(self, slug: str, agent: AgentRecord) -> None:
        self.validate(slug, agent)

        def change(doc: dict[str, Any]) -> tuple[AgentRecord, AgentRecord]:
            current = occupants_of(doc).get(agent.seat)
            if not current or any(getattr(agent, field) != getattr(current, field) for field in IMMUTABLE):
                self.conflict(slug, "stale or changed execution identity")
            if current.state == "ended":
                return current, current
            written = self._land(slug, doc, current, agent)
            return written, current

        written, current = self._fenced(slug, change)
        if written != current or _read_before_launch(current, agent):
            latest = partial(self._row, slug, written, listed_only=written == current)
            self._project(slug, (written.name,), written, current, latest=latest)

    def _land(
        self, slug: str, doc: dict[str, Any], current: AgentRecord, written: AgentRecord, *, taken_back: bool = False
    ) -> AgentRecord:
        written, conflict = _resolve(current, written, revive=True, taken_back=taken_back)
        if conflict:
            self.conflict(slug, "runtime target identity is immutable after binding")
        self.check_uid(slug, written, doc)
        if written != current:
            doc["executions"][written.execution_id] = written.row()
        return written

    def revive(self, slug: str, agent: AgentRecord, *, taken_back: bool = False) -> None:
        """Land an explicit resume onto its own execution even when that execution is ``ended``, carrying the same
        identity routing store.put_agent uses: a legacy agent with no execution identity still lands through the
        plain projection write; a stale write has no path to this method, only the deliberate revival a seat's own
        resume constructs. Only ``taken_back``, a handoff the operator's keep going took back, lets a finished
        execution work again."""
        managed = _has_identity(agent) or self.managed(slug, agent.name)
        with _writes(slug):
            timing.timed(self._revive_dispatch, slug, agent, managed, taken_back)

    def _revive_dispatch(self, slug: str, agent: AgentRecord, managed: bool, taken_back: bool = False) -> None:
        if managed or not self.store.project_legacy(slug, agent, lambda: self.named(slug, agent.name)):
            self._revive(slug, agent, taken_back)

    def _revive(self, slug: str, agent: AgentRecord, taken_back: bool = False) -> None:
        self.validate(slug, agent)

        def change(doc: dict[str, Any]) -> tuple[AgentRecord, AgentRecord]:
            current = occupants_of(doc).get(agent.seat)
            if not current or any(getattr(agent, field) != getattr(current, field) for field in IMMUTABLE):
                self.conflict(slug, "stale or changed execution identity")
            written = self._land(slug, doc, current, agent, taken_back=taken_back)
            return written, current

        written, current = self._fenced(slug, change)
        if written != current:
            self._project(slug, (written.name,), written, current, latest=partial(self._row, slug, written))

    def set_pane(self, slug: str, execution_id: str, pane_id: str) -> None:
        with _writes(slug):
            self._set_pane(slug, execution_id, pane_id)

    def _set_pane(self, slug: str, execution_id: str, pane_id: str) -> None:
        listed = self.store.listed(slug)

        def change(doc: dict[str, Any]) -> Any:
            raw = doc["executions"].get(execution_id) or doc["archive"].pop(execution_id, None)
            if not raw:
                self.conflict(slug, "unknown execution identity; display labels cannot identify attempts")
            current = _record(raw)
            heads = {head.execution_id for head in occupants_of(doc).values()}
            updated = with_pane(current, pane_id)
            doc["executions"][execution_id] = updated.row()
            return (updated, current) if execution_id in heads and current.name in listed else None

        shown = self._fenced(slug, change)
        if shown is not None:
            self.store.project_agent(slug, *shown, latest=partial(self._row, slug, shown[0], listed_only=True))

    def set_launch(self, slug: str, execution_id: str, decision: dict[str, Any], only_from: str = "") -> bool:
        """Writes a hive's launch decision onto its execution inside the fence; False when the execution no longer
        heads its seat, its agent left the live list, or ``only_from`` names a state the execution has left for one the
        decision would change, so a dropped agent never reappears and a late start never revives a finished one, while
        a redelivered decision already on the execution projects it again."""
        with _writes(slug):
            listed = self.store.listed(slug)

            def change(doc: dict[str, Any]) -> Any:
                raw = doc["executions"].get(execution_id)
                heads = {head.execution_id for head in occupants_of(doc).values()}
                if not raw or execution_id not in heads or _record(raw).name not in listed:
                    return None
                current = _record(raw)
                updated = replace(current, **decision)
                if only_from and current.state != only_from and updated != current:
                    return None
                doc["executions"][execution_id] = updated.row()
                return updated, current

            shown = self._fenced(slug, change)
            if shown is None:
                return False
            self.store.project_agent(slug, *shown, latest=partial(self._row, slug, shown[0], listed_only=True))
            return True

    def reconcile(self, slug: str, runtime: Runtime, now_ms: int) -> list[str]:
        from scripts.codex_session.binding import BindingStore

        self.archive(slug)
        recorded = {agent.name for agent in self.agents(slug)}
        live, actions = runtime.live_names(), []
        for agent in self.occupants(slug).values():
            if not _orphan_state(agent, now_ms) or agent.name in recorded or agent.name in live:
                continue
            if _process_gone(self.store, agent, runtime) and self.end_orphan(slug, agent, now_ms):
                actions.append(f"ended orphan execution {agent.execution_id} for {agent.name}")
        BindingStore(self.store).sweep_ended(slug, now_ms)
        return actions

    def end_orphan(self, slug: str, agent: AgentRecord, now_ms: int) -> bool:
        listed = self.store.listed(slug)
        ended = replace(agent, state="ended").row()

        def end(doc: dict[str, Any]) -> Any:
            current = occupants_of(doc).get(agent.seat)
            if current != agent or not _orphan_state(agent, now_ms) or agent.name in listed:
                return False
            doc["executions"][agent.execution_id] = ended
            return True

        def undo(doc: dict[str, Any]) -> Any:
            if doc["executions"].get(agent.execution_id) == ended:
                doc["executions"][agent.execution_id] = agent.row()

        if not self._fenced(slug, end):
            return False
        if agent.name not in self.store.listed(slug):
            return True
        self._fenced(slug, undo)
        return False


def _validate_target(backend, target, refuse):
    if not isinstance(target, dict):
        refuse("runtime target must be a structured identity")
    allowed = (
        {"pod_namespace", "pod_name", "pod_uid"}
        if backend == "kubernetes"
        else {"host_id", "server_id", "process_namespace", "pid", "pid_start"}
    )
    if set(target) - allowed:
        refuse("unsupported runtime target identity field")
    if backend == "kubernetes" and not all(
        isinstance(target.get(field), str) and target[field] for field in ("pod_namespace", "pod_name")
    ):
        refuse("Kubernetes target requires namespace and Pod name")
    for field, value in target.items():
        if field == "pid":
            if type(value) is not int or value < 1:
                refuse("runtime PID must be a positive integer")
        elif field == "pid_start":
            if type(value) is not int or value < 1:
                refuse("runtime PID start time must be a positive integer")
        elif not isinstance(value, str):
            refuse("runtime target identity must be a string")


def _invalid(slug: str, agent: AgentRecord) -> bool:
    if agent.runtime_backend not in ("local", "kubernetes"):
        return True
    if not is_seat(agent.seat) or not agent.seat.endswith(f"@{slug}"):
        return True
    if not isinstance(agent.runtime_target, dict):
        return True
    reasons: list[str] = []
    _validate_target(agent.runtime_backend, cast(dict[str, Any], agent.runtime_target), reasons.append)
    return bool(reasons)


def _check_binding(previous, current, refuse):
    if set(previous) == {"host_id"} and set(current) == {"host_id", "process_namespace", "pid", "pid_start"}:
        if previous["host_id"] == current["host_id"]:
            return
    for field in sorted(set(previous) | set(current)):
        if field == "pod_uid" and not previous.get(field):
            continue
        if previous.get(field) != current.get(field):
            refuse("runtime target identity is immutable after binding")


def _binding_conflict(previous: dict[str, Any], current: dict[str, Any]) -> bool:
    reasons: list[str] = []
    _check_binding(previous, current, reasons.append)
    return bool(reasons)


def _same_host_process(previous: dict[str, Any], current: dict[str, Any]) -> bool:
    """Whether both targets name a process of one host, which a resume there replaces with its own: only a write with a
    later launch moves the recorded process, and an older copy never brings the ended one back."""
    process = {"process_namespace", "pid", "pid_start"}
    if not process <= set(previous) or not process <= set(current):
        return False
    place = [{key: value for key, value in target.items() if key not in process} for target in (previous, current)]
    return place[0] == place[1]


def _resolve(
    current: AgentRecord, agent: AgentRecord, *, revive: bool = False, taken_back: bool = False
) -> tuple[AgentRecord, bool]:
    """Resolve an execution write, preserving ended records unless revival is explicit and finished ones unless
    their handoff was taken back, keeping the launch decision
    the execution holds wherever a write lacking both its profile and its profile decision, a copy read before that
    decision landed, carries it empty, and keeping the recorded launch from a copy read before it."""
    if current.state == "ended":
        if not revive:
            return current, False
    written = agent
    if current.state == "finished" and written.state != "ended" and not taken_back:
        written = replace(written, state="finished")
    if _read_before_ack(written.runtime_target, current.runtime_target):
        written = replace(written, **{field: getattr(current, field) for field in LAUNCH_BINDING})
    if (current.profile_decision or (current.profile and not written.harness)) and not (
        written.profile_decision or written.profile
    ):
        written = replace(
            written, **{field: getattr(current, field) for field in LAUNCH_DECISION if not getattr(written, field)}
        )
    written = with_launch(current, agent, written)
    if agent.launched_at != current.launched_at and _same_host_process(current.runtime_target, written.runtime_target):
        older = agent.launched_at < current.launched_at
        return (replace(written, runtime_target=current.runtime_target) if older else written), False
    conflict = _binding_conflict(
        cast(dict[str, Any], current.runtime_target), cast(dict[str, Any], written.runtime_target)
    )
    return written, conflict


def _read_before_launch(current: AgentRecord, agent: AgentRecord) -> bool:
    """Whether ``agent`` is a copy read before the launch that ``current``, not ended, records: it holds an earlier
    launch time, or none."""
    return current.state != "ended" and agent.launched_at < current.launched_at


def with_observation(current: AgentRecord, before: AgentRecord, after: AgentRecord) -> AgentRecord:
    changes = {
        field: value
        for field, value in after.row().items()
        if value != getattr(before, field) and getattr(current, field) == getattr(before, field)
    }
    return replace(current, **changes)


def with_launch(current: AgentRecord, agent: AgentRecord, written: AgentRecord) -> AgentRecord:
    """``written`` with the launch ``current`` records where ``agent`` is a copy read before it: over its pane, its pod
    and what the copy has empty when it holds no launch, else over all a launch writes, and over any state that does not
    end the agent."""
    if not _read_before_launch(current, agent):
        return written
    if agent.launched_at:
        kept = [*RELAUNCH_RECORD, *(["state"] if written.state not in TERMINAL_STATES else [])]
    else:
        kept = [field for field in LAUNCH_RECORD if not getattr(written, field)]
        kept += [field for field in ("pane_id", "member") if getattr(current, field)]
        kept += ["state"] if written.state in UNLAUNCHED_STATES else []
    return replace(written, **{field: getattr(current, field) for field in kept})


def relaunched_at(agent: AgentRecord, at: int) -> int:
    """The launch time of a launch or pane that replaces the one ``agent`` records: ``at``, or one step past the recorded
    time when the clock that gave ``at`` runs behind, so every copy read before it is older."""
    return max(at, agent.launched_at + 1)


def with_pane(agent: AgentRecord, pane_id: str) -> AgentRecord:
    """The agent in another pane of the launch it records, if any, so every copy read before the move is older."""
    if agent.pane_id == pane_id or not agent.launched_at:
        return replace(agent, pane_id=pane_id)
    return replace(agent, pane_id=pane_id, launched_at=relaunched_at(agent, agent.launched_at))


def _read_before_ack(written, stored):
    return set(written) == {"host_id"} and stored != written and stored.get("host_id") == written["host_id"]


def _finished_life(row, agent):
    return row["state"] == "finished" and row["pane_id"] == agent.pane_id and agent.state != "ended"


def _has_identity(agent):
    return bool(
        agent.execution_id or agent.generation or agent.runtime_backend != "local" or agent.runtime_target or agent.hive
    )


def _orphan_state(agent: AgentRecord, now_ms: int) -> bool:
    from scripts.swarm.master_start import DEADLINE_MS

    if agent.state == "starting":
        return now_ms - agent.started_at >= DEADLINE_MS
    return agent.state == "working"


def _process_gone(store: RedisStore, agent: AgentRecord, runtime: Runtime) -> bool:
    from scripts.hive import reports

    if runtime.reported(agent):
        return False
    remote = reports.host(agent)
    if remote:
        report = reports.judged(store.hive_report(remote), agent)
        return report is not None and agent.name not in report["names"]
    if agent.runtime_backend != "local":
        return runtime.observe(agent).state == "dead"
    return True
