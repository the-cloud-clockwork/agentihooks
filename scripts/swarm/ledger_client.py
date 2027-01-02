"""The swarm's view of a swarm ledger: read tasks, write task fields, comments and chat through the ledger API route
code over the shared database."""

import os
import sys
import urllib.error
import uuid
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode

from scripts.swarm import notice_text, tenure
from scripts.swarm.store import SwarmError

if TYPE_CHECKING:
    from scripts.swarm_ledger.repository import live_rows

LEDGER_DIR = Path(__file__).resolve().parents[1] / "swarm_ledger"
SERVICE_AUTHORS = ("swarm", None)


class LedgerGone(SwarmError):
    pass


class LedgerRefused(SwarmError):
    """A write the ledger refused, with the task rows and refused operation ids its answer held: the other operations
    of a batch landed. A write refused whole names no operation."""

    tasks: Sequence[dict[str, Any]] = ()
    rejected: Sequence[str] = ()


class LedgerUnreachable(SwarmError):
    pass


class LedgerOffline(LedgerUnreachable):
    """A fresh read refused while the pass runs from its last good view; the step that needs it is skipped."""


UNREACHABLE = (
    "ledger server not answering",
    "server refused: 5",
    "unauthenticated:",
    "ledger talk queued while the server was down",
    "the local inbox outbox is full",
)


OFFLINE: ContextVar[bool] = ContextVar("tick_ledger_offline", default=False)
SLOW: ContextVar[bool] = ContextVar("tick_ledger_slow", default=False)
SENT_AS: ContextVar[str] = ContextVar("ledger_task_operation", default="")
OFFLINE_READ = "the pass runs from its last good view while the server is slow or down, fresh reads wait"
SNAPSHOT_TIMEOUT_S = 3.0
EXPORT_TIMEOUT_S = 30.0
OPS_LIMIT = 100


@contextmanager
def sent_as(operation: str) -> Generator[None]:
    """Send the task update inside as ``operation``: one the ledger took already is answered with its saved outcome."""
    token = SENT_AS.set(operation)
    try:
        yield
    finally:
        SENT_AS.reset(token)


def offline() -> bool:
    """Whether the pass runs from its last good view, set at its start or by any step that saw the server stop."""
    from scripts.tick import view

    return OFFLINE.get() or view.offline()


def slow() -> bool:
    """Whether the read that left the pass on its last good view only timed out, so its writes are still sent first."""
    from scripts.tick import view

    return SLOW.get() or view.slow()


def _guarded(slug: str, ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``ops``, refused as the server would refuse them when a task write's guard fails against the held view."""
    from scripts.tick import view

    held = view.current()
    for op in ops:
        found = held.read("tasks", op["item"].removeprefix("tasks/")) if held and op["op"] == "task_update" else None
        row = cast(dict[str, Any], found) if isinstance(found, dict) else None
        if row is not None and _moved(row, op):
            raise LedgerRefused(f"ledger {slug} refused: {op['item']} moved since the last good view")
    return ops


def _moved(row: dict[str, Any], op: dict[str, Any]) -> bool:
    """Whether held task ``row`` fails the state or field guard of write ``op``, judged as the server judges it."""
    _ledger()
    from scripts.swarm_ledger import ledger_tasks

    return bool(ledger_tasks._guarded(row, op))  # pyright: ignore[reportPrivateUsage]


def _queued(ops: list[dict[str, Any]], answer: dict[str, Any]) -> dict[str, Any]:
    """The answer of ``ops`` queued in the outbox, carrying the held view with their task fields applied."""
    from scripts.tick import view

    return {**view.queued(ops), **answer}


def _offline_write(ledger: Any, slug: str, ops: list[dict[str, Any]], service: bool) -> dict[str, Any]:
    """``ops`` queued in the outbox while the pass runs from its last good view, refused as the server would refuse
    them against that view, and unreachable when the outbox cannot take them."""
    try:
        return _queued(ops, ledger.queue(slug, _guarded(slug, ops), service))
    except SystemExit as exc:
        if not isinstance(exc.code, str):
            raise
        raise LedgerUnreachable(f"ledger {slug}: {exc}") from exc


def _failure(slug: str, stop: SystemExit) -> SwarmError:
    """The ledger error that the exit text of a ledger call stands for. An exit without a text is a stop order, never
    the ledger's answer, and is raised again untouched."""
    if not isinstance(stop.code, str):
        raise stop
    refused = stop.code.startswith("server refused: 4")
    error = LedgerRefused if refused else LedgerUnreachable if stop.code.startswith(UNREACHABLE) else SwarmError
    return error(f"ledger {slug}: {stop.code}")


def _accepted(slug, state):
    if "queued" in state:
        raise LedgerUnreachable(f"ledger {slug}: the server is not answering, the post waits in the local outbox")


def _ledger() -> Any:
    from scripts.swarm_ledger import ledger

    return ledger


def ledger_missing(exc: BaseException) -> bool:
    """Whether the error says that the ledger does not exist, and not that the server refused or did not answer."""
    if not isinstance(exc, urllib.error.HTTPError):
        return isinstance(exc, LedgerGone)
    return exc.code == 404 and "ledger_missing" in _ledger().refusal_text(exc)


def _refusal_detail(slug: str, state: dict[str, Any]) -> str:
    from scripts.swarm_ledger.ledger import core

    reasons: list[str] = []
    for warning in state.get("_meta", {}).get("warnings", []):
        if core.size_warning(warning):
            print(f"ledger {slug} warning: {warning}", file=sys.stderr)
        else:
            reasons.append(warning)
    return "; ".join(reasons) or str(state["rejected"])


@dataclass(frozen=True)
class FreezeWords:
    """The words and queue place a focus write carries."""

    reason: str = ""
    quote: str = ""
    position: str = ""
    only: bool = False
    lock: str = ""


class LedgerClient:
    def __init__(self, service: bool = False, read_timeout: float | None = None) -> None:
        self.service = service
        self.read_timeout = read_timeout

    def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        with tenure.write() if ops else nullcontext():
            return self._asked(slug, ops)

    def _asked(self, slug: str, ops: list[dict[str, Any]] | None) -> dict[str, Any]:
        from scripts.swarm import lease

        if ops is not None and (epoch := lease.epoch_for(slug)) is not None:
            ops = [{**op, "controller_epoch": epoch} for op in ops]
        service = self.service or bool(ops) and all(op.get("by") in SERVICE_AUTHORS for op in ops)
        if service:
            from scripts.swarm_ledger.authority_context import REMOTE_SERVICE, service_refused

            if service_refused(slug):
                raise SwarmError(f"ledger {slug}: {REMOTE_SERVICE}")
        ledger = _ledger()
        held_offline = offline()
        if held_offline and not ops:
            raise LedgerOffline(f"ledger {slug}: {OFFLINE_READ}")
        try:
            if held_offline and ops and not slow():
                return _offline_write(ledger, slug, ops, service)
            if service:
                from scripts.tick.adapters import database_ledger

                with database_ledger.acting(""):
                    state = ledger.call(slug, ops)
            else:
                state = ledger.call(slug, ops)
        except ledger.Missing as exc:
            raise LedgerGone(str(exc)) from exc
        except SystemExit as exc:
            from scripts.tick import view

            error = _failure(slug, exc)
            view.stopped(exc.__context__)
            unreachable = isinstance(error, LedgerUnreachable)
            if unreachable and held_offline and ops:
                return _offline_write(ledger, slug, ops, service)
            raise error from exc
        if state.get("rejected"):
            refused = LedgerRefused(f"ledger {slug} refused: {_refusal_detail(slug, state)}")
            refused.tasks = state.get("tasks", ())
            refused.rejected = state["rejected"]
            raise refused
        if ops:
            from scripts.tick import view

            view.wrote()
        return state

    def _resource(self, slug: str, path: str, collection: bool = False) -> Any:
        if offline():
            raise LedgerOffline(f"ledger {slug}: {OFFLINE_READ}")
        bound: dict[str, Any] = {} if self.read_timeout is None else {"timeout": self.read_timeout, "attempts": 1}
        try:
            return _ledger().resource(slug, path, collection=collection, **bound)
        except OSError as exc:
            from scripts.tick import view

            view.stopped(exc)
            raise

    def state(self, slug):
        return self._call(slug)

    def metadata(self, slug):
        return self._resource(slug, "metadata")

    def tasks(self, slug: str) -> list[dict[str, Any]]:
        return self._resource(slug, "tasks", collection=True)

    def tasks_targeting(self, slug: str, url: str) -> list[dict[str, Any]]:
        """The tasks naming this pull request, read by a scoped query instead of the whole tasks collection.

        A ledger server older than the targets query refuses it as schema_invalid; only then is the whole
        collection read and filtered here, so queueing keeps working until that server is redeployed.
        """
        from scripts.swarm_ledger.api.task_list import pull_links

        rows: list[Any]
        try:
            rows = self._resource(slug, f"tasks?{urlencode({'targets': url})}")
        except urllib.error.HTTPError as exc:
            from scripts.swarm_ledger.api.client import failure

            replay, error = failure(exc)
            if exc.code != 400 or error.get("code") != "schema_invalid":
                raise replay from None
            rows = self.tasks(slug)
        found: list[dict[str, Any]] = [row for row in rows if url in pull_links(row)]
        return found

    def tasks_where(
        self,
        slug: str,
        ids: Iterable[str] = (),
        states: Iterable[str] = (),
        pinned: bool = False,
        branches: Iterable[str] = (),
        fields: Iterable[str] = (),
        phases: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """The task rows matching every given filter, read by a narrow query instead of the whole ledger."""
        query = where_query(ids, states, pinned, branches, fields, phases)
        rows: list[dict[str, Any]] = self._resource(slug, f"tasks?{urlencode(query)}")
        return rows

    def members(self, slug: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self._resource(slug, "members", collection=True)
        return rows

    def thread_entries(self, slug: str, record: str, name: str) -> list[dict[str, Any]]:
        """Every entry of one record's thread, such as a phase's comments, read page by page without the record."""
        collection, _, item_id = record.partition("/")
        entries: list[dict[str, Any]] = self._resource(
            slug, f"{collection}/{quote(item_id, safe='')}/{name}", collection=True
        )
        return entries

    def artifacts(self, slug: str) -> list[dict[str, Any]]:
        """The ledger's artifact rows, read without the rest of the ledger."""
        rows: list[dict[str, Any]] = self._resource(slug, "artifacts", collection=True)
        return rows

    def parts(self, slug: str, *keys: str) -> dict[str, Any]:
        """The named parts of the ledger as its whole document holds them, such as ``overview`` or ``tasks/t1`` with
        its comments, read in one transaction without the rest."""
        return _stored(slug, lambda storage, folder: storage.read_ledger(folder, slug, *keys))

    def listed(self, slug: str, collection: str, names: tuple[str, ...]) -> list[dict[str, Any]]:
        """Every row of a collection in stored order, cut to the plain fields ``names``."""
        found = _stored(slug, lambda storage, folder: storage.read_flags(folder, slug, (collection,), names))
        rows: list[dict[str, Any]] = found[collection]
        return rows

    def freezes(self, slug: str) -> list[dict[str, Any]]:
        """The ledger's focus records, read without its tasks."""
        return self._resource(slug, "freezes", collection=True)

    def focus_tasks(self, slug: str, target: str) -> list[dict[str, Any]]:
        return self._resource(slug, f"focus/{target}/tasks", collection=True)

    def freezes_covering(self, slug: str, task: str) -> list[dict[str, Any]]:
        """The focus records whose target covers one task, read by a scoped query.

        A ledger server older than the task query refuses it as schema_invalid; only then is the whole freezes
        collection read, which holds every covering record.
        """
        rows: list[dict[str, Any]]
        try:
            rows = self._resource(slug, f"freezes?{urlencode({'task': task})}")
        except urllib.error.HTTPError as exc:
            from scripts.swarm_ledger.api.client import failure

            replay, error = failure(exc)
            if exc.code != 400 or error.get("code") != "schema_invalid":
                raise replay from None
            rows = self.freezes(slug)
        return rows

    def focus_verdicts(self, slug: str, target: str) -> dict[str, Any] | None:
        """The claim gate verdict on every task under a focus target, or None when no such target exists."""
        try:
            return self._resource(slug, f"focus/{target}")
        except urllib.error.HTTPError as exc:
            from scripts.swarm_ledger.api.client import failure

            replay, error = failure(exc)
            if exc.code != 404 or error.get("code") != "resource_missing":
                raise replay from None
            return None

    def alerts(self, slug: str) -> list[dict[str, Any]]:
        """The ledger's alerts, read without the rest of the ledger."""
        return self._resource(slug, "alerts", collection=True)

    def task(self, slug, task_id):
        """One task without its threads, or None when the ledger holds no such task."""
        return self.item(slug, f"tasks/{task_id}")

    def watchdog_copy(self, slug: str) -> dict[str, Any]:
        """The newest watchdog document copy stored on the ledger, empty when none is stored."""
        copy: dict[str, Any] = self._resource(slug, "watchdog")
        return copy

    def store_watchdog_copy(self, slug: str, text: str, by: str) -> None:
        self._call(slug, [_op("watchdog_copy", by, text=text)])

    def item(self, slug, path):
        """One item by its list path, or None when the ledger holds no such item."""
        name, _, item_id = path.partition("/")
        try:
            return self._resource(slug, f"{name}/{quote(item_id, safe='')}")
        except urllib.error.HTTPError as exc:
            from scripts.swarm_ledger.api.client import failure

            replay, error = failure(exc)
            if exc.code != 404 or error.get("code") != "resource_missing":
                raise replay from None
            return None

    def blocker(self, slug, kind, by, item, fields):
        self._call(slug, [_op(kind, by, item=item, **fields)])

    def events(self, slug):
        return self._resource(slug, "events", collection=True)

    def chat(self, slug):
        return self._resource(slug, "chat", collection=True)

    def hierarchy(self, slug):
        return self._resource(slug, "hierarchy", collection=True)

    def ancestors(self, slug: str, node: str) -> list[dict[str, Any]]:
        """The hierarchy rows above one node, farthest first; a node the hierarchy lacks is refused, never empty."""
        rows: list[dict[str, Any]] = self._resource(slug, f"hierarchy/ancestors/{quote(node)}")
        return rows

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_state: Iterable[str] = (),
        if_match: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        guard: dict[str, Any] = {"if_state": list(if_state)} if if_state else {}
        if if_match is not None:
            guard["if_match"] = if_match
        op = _op("task_update", by, item=f"tasks/{task_id}", fields=fields, **guard)
        if operation := SENT_AS.get():
            op.update(id=operation, operation_id=operation)
        state = self._call(slug, [op])
        return next((t for t in state.get("tasks", []) if t["id"] == task_id), {})

    def finish_tasks(
        self, slug: str, texts: dict[str, str], fields: dict[str, Any], by: str, if_state: tuple[str, ...]
    ) -> set[str]:
        """Write ``fields`` on every task of ``texts`` in one write, then comment and return those that are done.

        A partly refused write still comments the tasks that landed before its refusal is raised.
        """
        if not texts:
            return set()
        ops = [
            _op("task_update", by, item=f"tasks/{task_id}", fields=dict(fields), if_state=list(if_state))
            for task_id in texts
        ]
        refused: LedgerRefused | None = None
        try:
            rows = self._call(slug, ops).get("tasks", [])
        except LedgerRefused as exc:
            refused, rows = exc, exc.tasks
        done = {row["id"] for row in rows if row["id"] in texts and row.get("state") == "done"}
        self.comment_tasks(slug, {task_id: text for task_id, text in texts.items() if task_id in done}, by)
        if refused:
            raise refused
        return done

    def rename_agent(self, slug, old, new):
        self._call(slug, [_op("agent_rename", "swarm", old=old, new=new)])

    def add_task(self, slug, fields, by):
        self._call(slug, [{**_op("task_add", by), **fields}])

    def _notice(self, slug: str, op: dict[str, Any], kind: str) -> bool:
        op = {**op, "text": notice_text.plain(op["text"], kind)}
        try:
            self._call(slug, [op])
        except LedgerRefused as exc:
            if "runs" in op:
                raise
            print(f"swarm notice dropped, the ledger refused it: {exc}", file=sys.stderr)
            return False
        return True

    def _write(self, slug, op, kind="comment"):
        if op.get("by") == "swarm":
            return self._notice(slug, op, kind)
        else:
            self._call(slug, [op])

    def last_comment(self, slug: str, task_id: str, by: str) -> str:
        """The text of the newest comment ``by`` wrote on the task, answers to the operator aside, or an empty text
        when there is none or the ledger does not answer the read."""
        try:
            rows: list[dict[str, Any]] = self._resource(slug, f"tasks/{task_id}/comments", collection=True)
        except (OSError, LedgerUnreachable) as exc:
            print(f"ledger {slug}: the comments of {task_id} were not read: {exc}", file=sys.stderr)
            return ""
        own = (row for row in reversed(rows) if row.get("by") == by and not row.get("deleted") and "to" not in row)
        return next((str(row["text"]) for row in own), "")

    def comment(self, slug, task_id, text, by):
        self._write(slug, _op("add", by, thread=f"tasks/{task_id}/comments", text=text))

    def comment_beside(self, slug: str, task_id: str, text: str, by: str) -> None:
        """Post ``text`` as an entry of its own, which replaces no comment of ``by`` and is replaced by none. The same
        text again on the task adds nothing."""
        entry = uuid.uuid5(uuid.NAMESPACE_URL, f"{task_id} {by} {text}").hex
        op = _op("add", by, thread=f"tasks/{task_id}/comments", text=text, notice=True)
        self._write(slug, {**op, "id": f"add-{entry}"})

    def comment_tasks(self, slug: str, texts: dict[str, str], by: str) -> None:
        """Comment each task of ``texts`` in plain words, ``OPS_LIMIT`` a write, going on after a refused write."""
        ops = [
            _op("add", by, thread=f"tasks/{task_id}/comments", text=notice_text.plain(text))
            for task_id, text in texts.items()
        ]
        for start in range(0, len(ops), OPS_LIMIT):
            try:
                self._call(slug, ops[start : start + OPS_LIMIT])
            except LedgerRefused as exc:
                print(f"swarm notice dropped, the ledger refused it: {exc}", file=sys.stderr)

    def notice(self, slug, task_id, text):
        self._write(slug, _op("add", "swarm", thread=f"tasks/{task_id}/comments", text=text, notice=True))

    def capacity_comment(self, slug: str, task_id: str, text: str, at: int) -> None:
        self.comment(slug, task_id, text, by="swarm")

    def time_left(
        self,
        slug: str,
        slots: int,
        ci_minutes: float | None,
        fix_phase: str | None = None,
        watched: list[str] | None = None,
        lab: dict[str, Any] | None = None,
    ) -> None:
        sent = (("fix_phase", fix_phase), ("watched", watched), ("lab", lab))
        named = {key: value for key, value in sent if value is not None}
        self._call(slug, [_op("time_left", "swarm", slots=slots, ci_minutes=ci_minutes, **named)])

    def ack_events(self, slug: str, revision: int) -> None:
        self._call(slug, [_op("events_ack", "swarm", rev=revision)])

    def cross_message(self, slug: str, task_id: str, by: str, message: str) -> None:
        op = _op("cross_message", by, item=f"tasks/{task_id}", message=message)
        self._call(slug, [{**op, "id": f"cross-{message}"}])

    def set_phase(self, slug, phase_id, done, status):
        self._call(slug, [_op("set", "swarm", path=f"phases/{phase_id}/done", value=done, status=status)])

    def say(self, slug, text, by=None):
        op = _op("add", by, thread="chat", text=text, to="operator")
        if by is None:
            op.pop("by")
            op.pop("to")
        self._call(slug, [op])

    def relay(self, slug: str, text: str, by: str, op_id: str = "", reply_to: str = "") -> None:
        op = _op("add", by, thread="chat", text=text, to="operator")
        if op_id:
            op["id"] = op_id
        if reply_to:
            op["reply_to"] = reply_to
        _accepted(slug, LedgerClient(service=True)._call(slug, [op]))

    def relay_comment(self, slug: str, entry: str, text: str, by: str, op_id: str, reply_to: str = "") -> None:
        op = {**_op("add", by, thread=f"{entry}/comments", text=text, to="operator"), "id": op_id}
        if reply_to:
            op["reply_to"] = reply_to
        _accepted(slug, LedgerClient(service=True)._call(slug, [op]))

    def notify(self, slug, text):
        from scripts.gates import Who
        from scripts.swarm.naming import lane_of

        who = Who.from_env()
        author = who.name if who.pinned and lane_of(who.name) == "master" else "swarm"
        self._call(slug, [_op("notice", author, text=text)])

    def raise_alert(self, slug, source, text, item=None):
        fields = {"item": item} if item else {}
        self._call(slug, [_op("alert_raise", "swarm", source=source, text=text, **fields)])

    def close_alert(self, slug, alert_id, outcome):
        self._call(slug, [_op("alert_close", "swarm", target=alert_id, outcome=outcome)])

    def close_item_alerts(self, slug, item, outcome):
        self._call(slug, [_op("alert_close", "swarm", item=item, outcome=outcome)])

    def close_items_alerts(self, slug: str, items: list[str], outcome: str) -> set[str]:
        """Close the alerts of each item of ``items`` as the swarm, ``OPS_LIMIT`` closes per ledger write, going on
        after a refused write; return the items whose close the ledger refused."""
        ops: list[dict[str, Any]] = [_op("alert_close", "swarm", item=item, outcome=outcome) for item in items]
        refused: set[str] = set()
        for start in range(0, len(ops), OPS_LIMIT):
            batch = ops[start : start + OPS_LIMIT]
            try:
                self._call(slug, batch)
            except LedgerRefused as exc:
                named = [op["item"] for op in batch if op["id"] in exc.rejected]
                refused.update(named or [op["item"] for op in batch])
        return refused

    def followup(
        self,
        slug: str,
        text: str,
        needs_operator: bool = False,
        by: str = "swarm",
        *,
        runs: dict[str, Any] | None = None,
    ) -> bool | None:
        flag: dict[str, Any] = {"needs_operator": True} if needs_operator else {}
        if runs is not None:
            flag["runs"] = runs
        return self._write(slug, _op("add_item", by, list="followups", text=text, **flag), "item")

    def followup_once(self, slug, text, by, op_id):
        return "queued" not in self._call(slug, [{**_op("add_item", by, list="followups", text=text), "id": op_id}])

    def question(self, slug, text, by, op_id):
        self._call(slug, [{**_op("add_item", by, list="questions", text=text), "id": op_id}])

    def priority(self, slug, item, text):
        return self._write(slug, _op("priority", "swarm", item=item, text=text), "priority")

    def freeze(
        self, slug: str, verb: str, target: str, by: str | None = None, words: FreezeWords | None = None
    ) -> None:
        given = {key: value for key, value in asdict(words or FreezeWords()).items() if value}
        if verb == "unfreeze":
            given = {key: value for key, value in given.items() if key in ("reason", "quote")}
            op = _op("freeze_clear", by, target=target, **given)
        else:
            op = _op("freeze_set", by, verb=verb, target=target, **given)
        if by is None:
            op.pop("by")
        self._call(slug, [op])

    def ungroup_tasks(self, slug: str, lead: str, if_match: dict[str, list[str]] | None = None) -> None:
        guard = {} if if_match is None else {"if_match": if_match}
        self._call(slug, [_op("task_ungroup", "swarm", item=f"tasks/{lead}", **guard)])

    def rank_task(self, slug, task_id, rank, by, if_owned=False):
        guard = {"if_owned": True} if if_owned else {}
        self._call(slug, [_op("task_rank", by, item=f"tasks/{task_id}", rank=rank, **guard)])

    def clear_priority(self, slug, priority_id, reason):
        self._call(slug, [_op("priority_clear", "swarm", target=priority_id, reason=reason)])

    def clear_priorities(self, slug: str, cleared: list[tuple[str, str]]) -> set[str]:
        """Clear each ``(priority id, reason)`` of ``cleared`` as the swarm, ``OPS_LIMIT`` clears per ledger write, going
        on after a refused write; return the priority ids the ledger refused to clear."""
        ops: list[dict[str, Any]] = [
            _op("priority_clear", "swarm", target=priority_id, reason=reason) for priority_id, reason in cleared
        ]
        refused: set[str] = set()
        for start in range(0, len(ops), OPS_LIMIT):
            batch = ops[start : start + OPS_LIMIT]
            try:
                self._call(slug, batch)
            except LedgerRefused as exc:
                named = [op["target"] for op in batch if op["id"] in exc.rejected] or [op["target"] for op in batch]
                print(f"priority {', '.join(named)} not cleared, the ledger refused it: {exc}", file=sys.stderr)
                refused.update(named)
        return refused

    def comment_cleared(self, slug: str, item: str, text: str, reason: str) -> None:
        """Comment as the swarm on a blocked task whose priority was cleared, and clear in the same write the ask that
        comment becomes, so the priority does not come back."""
        comment = _op("add", "swarm", thread=f"{item}/comments", text=notice_text.plain(text, "comment"))
        try:
            self._call(slug, [comment, _op("priority_clear", "swarm", target=item, reason=reason)])
        except LedgerRefused as exc:
            print(f"swarm notice on {item} not settled, the ledger refused it: {exc}", file=sys.stderr)

    def comment_item(self, slug, item, text):
        self._write(slug, _op("add", "swarm", thread=f"{item}/comments", text=text))

    def mark_done(self, slug, item):
        self._call(slug, [_op("set", "swarm", path=f"{item}/done", value=True)])

    def answer_as_operator(self, slug, question, text):
        op = _op("add", None, thread=f"{question}/answers", text=text)
        op.pop("by")
        self._call(slug, [op])

    def add_source(self, slug, source, by):
        self._call(slug, [_op("source_add", by, source=source)])

    def summarize(self, slug, note, by):
        self._call(slug, [_op("summary_set", by, note=note)])

    def mark_closed(self, slug, by):
        self._call(slug, [_op("close", by)])

    def mark_swarm(self, slug, by="swarm"):
        self._call(slug, [_op("size_set", by, size="swarm")])

    def reopen(self, slug, by):
        self._call(slug, [_op("reopen", by)])
        self._lifecycle(slug, {"action": "restore"})

    def join(self, slug, name, role):
        self._call(slug, [_op("join", name, role=role)])

    def _lifecycle(self, slug: str, payload: dict[str, Any]) -> Any:
        from scripts.swarm import lease

        if (epoch := lease.epoch_for(slug)) is not None:
            payload = {**payload, "controller_epoch": epoch}
        ledger = _ledger()
        try:
            return ledger.client(slug).request(slug, "lifecycle/actions", payload)["data"]
        except urllib.error.HTTPError as exc:
            refused = LedgerGone if ledger_missing(exc) else LedgerRefused
            error = refused if 400 <= exc.code < 500 else SwarmError
            raise error(f"ledger {slug}: server refused: {exc.code} {ledger.refusal_text(exc)}") from exc
        except OSError as exc:
            raise LedgerUnreachable(f"ledger {slug}: {exc}") from exc

    def set_active(self, slug: str, on: bool) -> None:
        self._lifecycle(slug, {"action": "activate" if on else "deactivate"})

    def active(self, slug: str) -> bool:
        return bool(self._resource(slug, "life")["active"])

    def closed(self, slug):
        return bool(self._resource(slug, "metadata").get("closed_at"))

    def binned(self, slug):
        return self._lifecycle(slug, {"action": "binned"})


def _stored(slug: str, read: Callable[[Any, Path], dict[str, Any] | None]) -> dict[str, Any]:
    """What ``read`` finds in the ledger database; no answer or no such ledger raises, so neither is ever taken for an
    empty ledger."""
    from scripts.swarm_ledger import storage
    from scripts.swarm_ledger.repository.folder import ledger_folder

    try:
        found = read(storage, ledger_folder(os.environ))
    except storage.Error as exc:
        raise LedgerUnreachable(f"ledger {slug}: {exc}") from exc
    if not found:
        raise LedgerUnreachable(f"ledger {slug}: the database gave no answer or holds no such ledger")
    return found


def pass_state(ledger: Any, slug: str, scope: "live_rows.Scope | None" = None) -> dict[str, Any]:
    """The tasks of ledger ``slug`` the tick reads, with its metadata and phases: the tick pass's held view patched
    with one delta read while the pass holds a view of that ledger, else the ledger's own whole read. ``scope``
    names whether a reader needs the closed tasks; any scope but the tick's filters the whole read."""
    from scripts.swarm_ledger.repository import live_rows
    from scripts.tick import view

    held = view.document(slug) if scope is None else None
    if held is not None:
        return held
    doc = ledger.state(slug)
    if scope is None or scope == view.TICK_SCOPE:
        return doc
    answer = live_rows.answer(doc, scope)
    return {**doc, "tasks": answer.rows, live_rows.FROZEN_IDS: answer.frozen_ids}


def where_query(
    ids: Iterable[str] = (),
    states: Iterable[str] = (),
    pinned: bool = False,
    branches: Iterable[str] = (),
    fields: Iterable[str] = (),
    phases: Iterable[str] = (),
) -> dict[str, str]:
    """The tasks collection query naming only the filters given."""
    query = {
        "ids": ",".join(ids),
        "states": ",".join(states),
        "pinned": "1" if pinned else "",
        "branches": ",".join(branches),
        "fields": ",".join(fields),
        "phases": ",".join(phases),
    }
    return {key: value for key, value in query.items() if value}


def _op(kind, by, **fields):
    return {"op": kind, "id": f"{kind}-{uuid.uuid4().hex[:10]}", "by": by, **fields}
