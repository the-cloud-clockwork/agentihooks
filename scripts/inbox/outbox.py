"""Local outbox for inbox sends made while Redis is unreachable and ledger talk made while the ledger server is down.

Each destination replays in order once it returns, independent of the other.

A record names the item it writes, so a replay never writes twice; a full outbox refuses and never drops a record.
"""

import fcntl
import hashlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.inbox.store import Contended, DuplicateItem, Gone, InboxError, InboxStore, Item, new_item_id

FOLDER = "inbox-outbox"
NAME = "inbox-outbox.jsonl"
SKIPPED = "inbox-outbox.skipped.jsonl"
ATTEMPTS = "inbox-outbox.attempts.json"
ATTEMPTS_ENV = "AGENTIHOOKS_INBOX_OUTBOX_MAX_ATTEMPTS"
DEFAULT_ATTEMPTS = 3
MISSING = "inbox-outbox.missing.json"
MISSING_ENV = "AGENTIHOOKS_INBOX_OUTBOX_MISSING_TRIES"
DEFAULT_MISSING_TRIES = 10
MISSING_APART_S = 60
LOCK = "inbox-outbox.lock"
OPS = ("send", "reply", "close", "post", "say", "ledger")
APPEND_ONLY = ("add", "add_item", "relay", "answer")
MAX_ENV = "AGENTIHOOKS_INBOX_OUTBOX_MAX_BYTES"
WARN_ENV = "AGENTIHOOKS_INBOX_OUTBOX_WARN_BYTES"
DEFAULT_MAX_BYTES = 1_048_576
DEFAULT_WARN_BYTES = 786_432
BUSY_AGE_ENV = "AGENTIHOOKS_LEDGER_OUTBOX_BUSY_MAX_AGE_S"
DEFAULT_BUSY_AGE = 3600
QUEUED = (
    "agentihooks msg: Redis is unreachable or busy; the message is queued locally and replays when Redis returns, "
    "where its address is checked; a refused replay is told to its sender and kept in the skipped outbox"
)


class OutboxFull(InboxError):
    pass


class LedgerDown(Exception):
    pass


class LedgerBusy(LedgerDown):
    def __init__(self, message: str, targets: frozenset = frozenset()) -> None:
        super().__init__(message)
        self.targets = targets


class RevisionConflict(Exception):
    pass


@dataclass
class Report:
    applied: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    corrupt: int = 0
    left: int = 0


def home() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / FOLDER


def _older(name: str) -> Path:
    """The file an older release keeps in the AgentiHooks home root."""
    return home().parent / name


def _lines(target: Path) -> list[str]:
    try:
        return target.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        return []


def _movable() -> bool:
    """Whether an older release left records in the home root that this process may move; a sandboxed planner may not."""
    return any(_older(name).exists() for name in (NAME, SKIPPED)) and os.access(home().parent, os.W_OK)


def path() -> Path:
    return home() / NAME


def skipped_path() -> Path:
    return home() / SKIPPED


def attempts_path() -> Path:
    return home() / ATTEMPTS


def missing_path() -> Path:
    return home() / MISSING


def max_attempts(environ=None) -> int:
    env = os.environ if environ is None else environ
    return int(env.get(ATTEMPTS_ENV) or DEFAULT_ATTEMPTS)


def missing_tries() -> int:
    return int(os.environ.get(MISSING_ENV) or DEFAULT_MISSING_TRIES)


def status() -> dict:
    queued, skipped = (len(_lines(_older(name)) + _lines(home() / name)) for name in (NAME, SKIPPED))
    retrying = len(_saved(attempts_path())) + len(_saved(missing_path()))
    return {"queued": queued, "retrying": retrying, "set_aside": skipped}


def status_lines() -> list[str]:
    found = status()
    line = f"inbox outbox  queued {found['queued']}  retrying {found['retrying']}  set aside {found['set_aside']}"
    return [line] if any(found.values()) else []


def bounds(environ=None) -> tuple[int, int]:
    env = os.environ if environ is None else environ
    return int(env.get(MAX_ENV) or DEFAULT_MAX_BYTES), int(env.get(WARN_ENV) or DEFAULT_WARN_BYTES)


def busy_age(environ=None) -> int:
    env = os.environ if environ is None else environ
    return int(env.get(BUSY_AGE_ENV) or DEFAULT_BUSY_AGE)


def stale(entry: dict) -> bool:
    return time.time() - entry["args"]["queued_at"] > busy_age()


def checksum(body: dict) -> str:
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()


def record(op: str, by: str, args: dict[str, Any], item: str = "") -> dict[str, Any]:
    if op == "close" and args.get("kind") == "handoff":
        args = {**args, "handoff_id": new_item_id()}
    body = {"op": op, "by": by, "item": item or new_item_id(), "args": args}
    return {**body, "sum": checksum(body)}


def parse(line: str) -> dict | None:
    try:
        found = json.loads(line)
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("op") not in OPS:
        return None
    body = {key: value for key, value in found.items() if key != "sum"}
    return found if found.get("sum") == checksum(body) else None


def lane(entry: dict) -> str:
    return "ledger" if entry["op"] == "ledger" else "redis"


def waiting(destination: str = "") -> bool:
    """Whether records wait; for one destination, those a new write to it must queue behind, so none whose message or
    reader is not found."""
    lines = [*(_lines(_older(NAME)) if _movable() else []), *_lines(path())]
    if not destination:
        return bool(lines)
    missing = _saved(missing_path())
    return any((entry := parse(line)) and lane(entry) == destination and entry["sum"] not in missing for line in lines)


@contextmanager
def locked(blocking: bool = True, folder: Path | None = None) -> Iterator[bool]:
    folder = folder or home()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOCK).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _adopt() -> bool:
    """Move an older release's records ahead of the ones queued here; False while that release holds its own lock."""
    if not _movable():
        return True
    with locked(blocking=False, folder=home().parent) as held:
        if held:
            _older(ATTEMPTS).unlink(missing_ok=True)
            for name in (NAME, SKIPPED):
                _move(_older(name), home() / name)
    return held


def _move(source: Path, target: Path) -> None:
    """Put the lines of source ahead of target's, each once, so a move cut short before the unlink can run again."""
    moved = [line if line.endswith("\n") else line + "\n" for line in _lines(source)]
    if moved:
        seen = set(moved)
        _replace(target, "".join([*moved, *(line for line in _lines(target) if line not in seen)]))
    source.unlink(missing_ok=True)
    _sync_folder(source.parent)


def holds(item: str) -> bool:
    lines = _lines(_older(NAME)) + _lines(path())
    return any((entry := parse(line)) and entry["item"] == item for line in lines)


def append(entry: dict) -> None:
    line = json.dumps(entry) + "\n"
    limit, warn = bounds()
    with locked():
        size = path().stat().st_size if path().exists() else 0
        grown = size + len(line.encode())
        if grown > limit:
            raise OutboxFull(
                f"the local inbox outbox is full ({size} of {limit} bytes, {MAX_ENV}); this message was not "
                "queued and nothing queued was dropped: bring Redis back so the outbox replays"
            )
        with path().open("a") as handle:
            handle.write(line)
            _sync(handle)
        _sync_folder(home())
    if grown >= warn:
        print(
            f"agentihooks msg: warning: the local inbox outbox holds {grown} bytes of its {limit} byte limit",
            file=sys.stderr,
        )


def away() -> tuple[type[BaseException], ...]:
    """The errors of a store that does not answer, which also holds the names a send looks up."""
    from scripts.storage.errors import StoreError

    found = (StoreError, Contended, ConnectionError, TimeoutError)
    try:
        from nats.errors import ConnectionClosedError, NoRespondersError, NoServersError
        from nats.js.errors import ServiceUnavailableError
    except ImportError:
        return found

    from scripts.events.bus import BusClosed

    return (*found, ConnectionClosedError, NoRespondersError, NoServersError, ServiceUnavailableError, BusClosed)


def submit(
    store: InboxStore | None, entry: dict, apply: Callable[[InboxStore, dict[str, Any]], dict[str, Any]]
) -> dict:
    if store is not None and not waiting("redis"):
        try:
            return apply(store, entry)
        except away():
            pass
    append(entry)
    print(QUEUED, file=sys.stderr)
    return {"id": entry["item"], "op": entry["op"], "state": "queued"}


def flush(store: Any) -> Report:
    """Replay every queued record in order; a failing destination keeps that record and its later ones for later, and a
    resource still in revision conflict keeps only the later records that write it or a resource a kept record writes."""
    report = Report()
    if not waiting() and not _movable():
        return report
    with locked(blocking=False) as held:
        if held and _adopt():
            _replay(store, report)
    _tell(report)
    return report


def _replay(store: Any, report: Report) -> None:
    from scripts.inbox.cli import apply

    kept, down, held = [], {"redis"} if store is None else set(), set()
    tracked, missing, cap = _saved(attempts_path()), _saved(missing_path()), max_attempts()
    for line in _lines(path()):
        entry = parse(line)
        if entry is None:
            _set_aside(line, "corrupt")
            report.corrupt += 1
            continue
        try:
            if _keep_behind(entry, down, held) or _tried_lately(entry, missing):
                kept.append(line)
                continue
            apply(store, entry)
            report.applied.append(entry["item"])
        except DuplicateItem:
            report.already.append(entry["item"])
        except LedgerBusy as exc:
            if not stale(entry):
                _hold(entry, exc, down, held)
                kept.append(line)
                continue
            reason = f"{exc} for over {busy_age()} seconds ({BUSY_AGE_ENV})"
            _set_aside(line, reason)
            report.rejected.append((entry["item"], reason))
        except (*away(), LedgerDown):
            down.add(lane(entry))
            kept.append(line)
        except (InboxError, KeyError, TypeError, ValueError) as exc:
            if _still_waits(store, line, entry, exc, missing, report):
                kept.append(line)
        except Exception as exc:
            tracked[entry["sum"]] = tracked.get(entry["sum"], 0) + 1
            if _gave_up(store, line, entry, f"{type(exc).__name__}: {exc}", tracked[entry["sum"]], report, cap):
                continue
            down.add(lane(entry))
            kept.append(line)
    _finish(kept, tracked, missing, report)


def _finish(kept: list[str], tracked: dict[str, Any], missing: dict[str, Any], report: Report) -> None:
    sums = [json.loads(line)["sum"] for line in kept]
    for target, counts in ((attempts_path(), tracked), (missing_path(), missing)):
        _save(target, {key: counts[key] for key in sums if key in counts})
    report.left = sum(key not in missing for key in sums)
    if kept:
        _rewrite(kept)
    else:
        _clear()


def _tried_lately(entry: dict[str, Any], missing: dict[str, Any]) -> bool:
    return entry["sum"] in missing and time.time() - missing[entry["sum"]][1] < MISSING_APART_S


def _still_waits(
    store: Any, line: str, entry: dict[str, Any], exc: Exception, missing: dict[str, Any], report: Report
) -> bool:
    """Whether a refused record stays queued: a reply whose message or reader the store does not know, since the store
    may only just be back, and one whose reader or sender cannot be written to yet."""
    if entry["op"] == "reply" and isinstance(exc, Gone):
        tries = missing.get(entry["sum"], [0])[0] + 1
        missing[entry["sum"]] = [tries, time.time()]
        if tries < missing_tries():
            return True
        try:
            if _passed_on(store, entry):
                report.applied.append(entry["item"])
                return False
        except away():
            return True
    return not _reject(store, line, entry, str(exc), report)


def _passed_on(store: Any, entry: dict[str, Any]) -> bool:
    """Whether the text of a reply went to the reader its record names, as a plain message under the reply's own id."""
    from scripts.inbox.cli import apply

    args = entry["args"]
    if not args.get("to"):
        return False
    try:
        apply(store, {**entry, "op": "send", "args": {"address": args["to"], "text": args["text"], "fyi": args["fyi"]}})
    except DuplicateItem:
        return True
    except away():
        raise
    except Exception:
        return False
    return True


def _reject(store: Any, line: str, entry: dict[str, Any], reason: str, report: Report) -> bool:
    """Set a refused record aside, one of the inbox only once its sender is told and none that landed before; False
    while the store cannot take that."""
    if lane(entry) == "redis":
        try:
            if entry["op"] in ("send", "reply", "post") and _landed(store, entry):
                report.already.append(entry["item"])
                return True
            if entry["op"] != "post" or store.names.entry(entry["by"]):
                _tell_sender(store, entry, reason)
        except DuplicateItem:
            pass
        except away():
            return False
        except Exception as exc:
            reason = f"{reason}; its sender could not be told: {type(exc).__name__}: {exc}"
    _set_aside(line, reason)
    report.rejected.append((entry["item"], reason))
    return True


def _landed(store: Any, entry: dict[str, Any]) -> bool:
    try:
        return bool(store.locate_anywhere(entry["item"]))
    except Gone:
        return False


def _tell_sender(store: Any, entry: dict[str, Any], reason: str) -> None:
    from scripts.inbox.cli import SWARM

    what, again, lost = _lost(entry)
    text = (
        f"Your {what}: {reason.split(';')[0]}. It was queued while the message "
        f"store did not answer and is not tried again. If it still matters, {again}. "
        f"Its text:\n{lost}"
    )
    named = entry["sum"] if entry["op"] == "close" else entry["item"]
    store.send(SWARM, entry["by"], text, item_id=stable_id(f"{entry['op']} given up", named))


def _lost(entry: dict[str, Any]) -> tuple[str, str, Any]:
    """What became of a refused record, how its sender does it again, and its text."""
    args, item = entry["args"], entry["item"]
    text, send = args.get("text"), "send it with agentihooks msg send ADDRESS"
    if entry["op"] == "reply":
        return f"reply to message {args.get('id')} reached nobody", send, text
    if entry["op"] == "close":
        words = f"{args.get('kind')} {args.get('detail')}"
        return f"close of message {item} was refused", f"run agentihooks msg close {item} {words}", words
    if entry["op"] == "say":
        again = f"send it with agentihooks swarm {args.get('slug')} say to those who lack it"
        return f"say line to {args.get('to')} did not reach all its readers, maybe none", again, text
    return f"message to {args.get('address')} reached nobody", send, text


def _keep_behind(entry: dict, down: set, held: set) -> bool:
    if lane(entry) in down:
        return True
    shared = targets(entry)
    if held & shared:
        held.update(shared)
        return True
    return False


def _hold(entry: dict, exc: LedgerBusy, down: set, held: set) -> None:
    if exc.targets:
        held.update(exc.targets)
    else:
        down.add(lane(entry))


def _gave_up(store: Any, line: str, entry: dict[str, Any], error: str, count: int, report: Report, cap: int) -> bool:
    if count < cap:
        print(f"agentihooks msg: outbox replay stopped ({error})", file=sys.stderr)
        return False
    return _reject(store, line, entry, f"{error} on {count} replays ({ATTEMPTS_ENV})", report)


def _saved(target: Path) -> dict[str, Any]:
    try:
        return json.loads(target.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(target: Path, counts: dict[str, Any]) -> None:
    if counts:
        _replace(target, json.dumps(counts))
    else:
        target.unlink(missing_ok=True)


def _set_aside(line: str, reason: str) -> None:
    with skipped_path().open("a") as handle:
        handle.write(json.dumps({"reason": reason, "line": line}) + "\n")
        _sync(handle)


def _clear() -> None:
    path().unlink(missing_ok=True)
    _sync_folder(home())


def _rewrite(lines: list[str]) -> None:
    _replace(path(), "".join(lines))


def _replace(target: Path, text: str) -> None:
    descriptor, staged = tempfile.mkstemp(dir=home())
    with os.fdopen(descriptor, "w") as handle:
        handle.write(text)
        _sync(handle)
    os.replace(staged, target)
    _sync_folder(home())


def _sync_folder(folder: Path) -> None:
    directory = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _sync(handle) -> None:
    handle.flush()
    os.fsync(handle.fileno())


def _tell(report: Report) -> None:
    if report.left:
        print(
            f"agentihooks msg: {report.left} queued messages wait in {path()} for Redis or the ledger server",
            file=sys.stderr,
        )
    for _ in range(report.corrupt):
        print(f"agentihooks msg: a corrupt outbox record was skipped and kept in {skipped_path()}", file=sys.stderr)
    for item, reason in report.rejected:
        print(
            f"agentihooks msg: queued message {item} was refused on replay ({reason}); kept in {skipped_path()}",
            file=sys.stderr,
        )


def stable_id(*parts: str) -> str:
    """An item id fixed by what the item answers, so every retry of the same send writes it at most once."""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Post:
    sender: str
    address: str
    text: str
    ref: str = ""
    fyi: bool = False
    task: str = ""
    item: str = ""


def post(store: Any, message: Post) -> Item | None:
    """A send from swarm code, written now or queued on a Redis error; the live item, or None while it waits queued."""
    args = {"address": message.address, "text": message.text, "ref": message.ref, "fyi": message.fyi}
    entry = record("post", message.sender, {**args, "task": message.task}, item=message.item)
    try:
        found = submit(store, entry, lambda live, queued: apply_post(live, queued["by"], queued))
    except DuplicateItem:
        return store.locate_anywhere(entry["item"])
    return None if isinstance(found, dict) else found


def apply_post(store, by: str, entry: dict):
    args = entry["args"]
    return store.send(
        by, args["address"], args["text"], ref=args["ref"], fyi=args["fyi"], task=args["task"], item_id=entry["item"]
    )


def ledger_record(slug: str, ops: list, agent: str, service: bool) -> dict:
    args = {"slug": slug, "ops": ops, "agent": agent, "service": service, "queued_at": time.time()}
    return record("ledger", agent, args, item=ops[0]["id"])


def apply_ledger(store, by: str, entry: dict) -> dict:
    ops = entry["args"]["ops"]
    pinned = any(op.get("expected_revision") for op in ops)
    try:
        state = _send_ledger(entry["args"], ops)
    except RevisionConflict as exc:
        if not pinned:
            raise LedgerBusy(str(exc), targets(entry)) from None
        if not all(op["op"] in APPEND_ONLY for op in ops):
            raise InboxError(f"{exc} since this write was queued, so its expected revision can never apply") from None
        fresh = [{key: value for key, value in op.items() if key != "expected_revision"} for op in ops]
        try:
            state = _send_ledger(entry["args"], fresh)
        except RevisionConflict as again:
            raise LedgerBusy(str(again), targets(entry)) from None
    if state.get("rejected"):
        raise InboxError(f"the ledger server rejected {', '.join(state['rejected'])}")
    return state


def _send_ledger(args: dict, ops: list) -> dict:
    import urllib.error

    from scripts.swarm_ledger import ledger

    try:
        return ledger.replay(args["slug"], ops, args["agent"], args["service"])
    except urllib.error.HTTPError as exc:
        from scripts.swarm_ledger.api.client import failure

        error = failure(exc)[1]
        if error.get("code") == "revision_conflict":
            where = (error.get("details") or {}).get("path")
            raise RevisionConflict(
                f"the ledger server answered {exc.code} revision conflict" + (f" on {where}" if where else "")
            ) from None
        if exc.code >= 500 or exc.code == 429:
            raise LedgerBusy(f"the ledger server answered {exc.code}") from None
        raise InboxError(f"the ledger server refused it: {exc.code}") from None
    except OSError as exc:
        raise LedgerDown(str(exc)) from None


def targets(entry: dict) -> frozenset:
    from scripts.swarm_ledger.api import schemas

    if lane(entry) != "ledger":
        return frozenset()
    return frozenset(schemas.target(op) for op in entry["args"]["ops"])
