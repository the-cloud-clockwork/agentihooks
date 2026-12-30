"""Counts what a process asks the message servers for, by the function that asks and the subject it asks about.

Every program that opens the bus counts when AGENTIHOOKS_BUS_COUNTS names a file, which gets one JSON line at most every
EVERY_S seconds while the program asks and one when it ends. A line names its process and program, so the counts of
short programs and of a service that restarts often stand side by side.
"""

import atexit
import inspect
import json
import os
import re
import sys
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from types import FrameType
from typing import Any

COUNTS_ENV = "AGENTIHOOKS_BUS_COUNTS"
EVERY_S = 15.0
CALLERS = 4
SEGMENTS = 8
ASKED = 1024
BACKGROUND = "background"
ROOT = Path(__file__).resolve().parents[2]
PLUMBING = ("scripts/events/", "scripts/inbox/record", "scripts/storage/")
REFUSED = re.compile(rb'\s*\{\s*(?:"type"\s*:\s*"[^"]*"\s*,\s*)?"error"\s*:\s*\{')
VARIES = re.compile(r"\d")
FAILED = frozenset({"404", "408", "413", "503"})
API_CALL = re.compile(r"\.((?:STREAM|CONSUMER|DIRECT)\..+)")
PULL = "CONSUMER.MSG.NEXT."
WORD = re.compile(r"[a-z][a-z-]*")

Key = tuple[str, str]
CALLER: ContextVar[str] = ContextVar("bus_caller", default=BACKGROUND)
INSIDE: ContextVar[bool] = ContextVar("bus_request", default=False)


def callers(frame: FrameType | None) -> str:
    """The nearest CALLERS functions of this repository outside the store's own modules, the nearest first."""
    names: list[str] = []
    root = f"{ROOT}/"
    while frame is not None and len(names) < CALLERS:
        path = frame.f_code.co_filename
        name = path.removeprefix(root)
        if name != path and name.startswith(("scripts/", "hooks/")) and not name.startswith(PLUMBING):
            names.append(f"{name}:{frame.f_code.co_name}")
        frame = frame.f_back
    return " < ".join(names) or BACKGROUND


def shape(subject: str) -> str:
    """The first SEGMENTS parts of subject, with # for each that holds a number, as the names of agents and tasks do."""
    return ".".join("#" if VARIES.search(part) else part for part in subject.split(".")[:SEGMENTS])


def about(subject: str, data: bytes) -> str:
    """What a request asks for: its API call and the shape of the first subject its body names."""
    if (api := API_CALL.search(subject)) is None:
        return shape(subject)
    try:
        body: Any = json.loads(data or b"{}")
        config: dict[str, Any] = body.get("config") or {}
        several: list[str] = body.get("multi_last") or config.get("filter_subjects") or [""]
        named = shape(body.get("last_by_subj") or body.get("subjects_filter") or several[0])
    except (ValueError, AttributeError, TypeError, LookupError):
        named = ""
    return f"{api[1]} {named}".rstrip()


def size(data: bytes, headers: Mapping[str, str] | None) -> int:
    return len(data) + sum(len(name) + len(value) for name, value in (headers or {}).items())


def program_file() -> str:
    """This program's file, or its folder for a package."""
    path = Path(sys.argv[0])
    return path.parent.name if path.name == "__main__.py" else path.name


def program() -> str:
    """This program's file, its folder for a package, and its command, the first word after it. Later words may be
    values it was given."""
    command = [word for word in sys.argv[1:2] if WORD.fullmatch(word)]
    return " ".join([program_file(), *command])


class RequestCounts:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.started = self.since = time.time()
        self._lock = threading.RLock()
        self._rows: dict[Key, list[int]] = {}
        self._asked: OrderedDict[str, Key] = OrderedDict()

    def add(self, key: Key, requests: int = 0, received: int = 0, errors: int = 0) -> None:
        with self._lock:
            row = self._rows.setdefault(key, [0, 0, 0])
            row[0] += requests
            row[1] += received
            row[2] += errors

    def take(self) -> list[dict[str, Any]]:
        """What was counted since the last take, the most requests first."""
        with self._lock:
            rows, self._rows = self._rows, {}
        return [
            {"caller": caller, "subject": subject, "requests": row[0], "bytes": row[1], "errors": row[2]}
            for (caller, subject), row in sorted(rows.items(), key=lambda item: -item[1][0])
        ]

    def write(self) -> None:
        """Append what was counted since the last line, in one write, because many programs share the file."""
        now, rows = time.time(), self.take()
        since, self.since = self.since, now
        if not rows:
            return
        line = {"pid": os.getpid(), "program": program(), "started": self.started, "from": since, "to": now}
        try:
            with self.path.open("ab", buffering=0) as out:
                out.write(json.dumps({**line, "rows": rows}).encode() + b"\n")
        except OSError as error:
            print(f"bus: the request counts were not written to {self.path}: {error}", file=sys.stderr)

    def answered(self, key: Key, message: Any) -> None:
        data: bytes = message.data or b""
        headers: dict[str, str] = message.headers or {}
        failed = headers.get("Status") in FAILED and not key[1].startswith(PULL) or REFUSED.match(data) is not None
        self.add(key, received=size(data, headers), errors=int(failed))

    def _expect(self, inbox: str, key: Key) -> None:
        with self._lock:
            self._asked[inbox] = key
            while len(self._asked) > ASKED:
                self._asked.popitem(last=False)

    def attach(self, client: Any) -> None:
        """Count every request client makes from now on, and the messages that answer one on a subscription."""
        request, publish, subscribe = client.request, client.publish, client.subscribe

        async def counted_request(subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> Any:
            key = (CALLER.get(), about(subject, payload))
            self.add(key, requests=1)
            if ".CONSUMER.CREATE." in subject and (inbox := _deliver(payload)):
                self._expect(inbox, key)
            token = INSIDE.set(True)
            try:
                message = await request(subject, payload, *args, **kwargs)
            except Exception:
                self.add(key, errors=1)
                raise
            finally:
                INSIDE.reset(token)
            self.answered(key, message)
            return message

        async def counted_publish(
            subject: str, payload: bytes = b"", reply: str = "", *args: Any, **kwargs: Any
        ) -> None:
            if reply and API_CALL.search(subject) and not INSIDE.get():
                key = (CALLER.get(), about(subject, payload))
                self.add(key, requests=1)
                self._expect(reply, key)
            await publish(subject, payload, reply, *args, **kwargs)

        async def counted_subscribe(subject: str, *args: Any, **kwargs: Any) -> Any:
            subscription = await subscribe(subject, *args, **kwargs)
            subscription.next_msg = self._counted_next(subject, subscription.next_msg)
            return subscription

        client.request, client.publish, client.subscribe = counted_request, counted_publish, counted_subscribe

    def _counted_next(self, inbox: str, next_msg: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def counted(*args: Any, **kwargs: Any) -> Any:
            message = await next_msg(*args, **kwargs)
            with self._lock:
                key = self._asked.get(inbox) or (CALLER.get(), "subscription")
            self.answered(key, message)
            return message

        return counted


def _deliver(payload: bytes) -> str:
    try:
        body: Any = json.loads(payload)
        return str(body["config"].get("deliver_subject") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


_counts: RequestCounts | None = None
CALLS: Counter[int] = Counter()


def start() -> None:
    """Count this process's requests from now on when COUNTS_ENV names a file."""
    global _counts
    if _counts is None and (path := os.environ.get(COUNTS_ENV)):
        _counts = RequestCounts(Path(path))


def attach(client: Any) -> None:
    if _counts is not None:
        _counts.attach(client)


def called() -> None:
    """Count a call of this thread, and name the function that calls the bus for the coroutine it is about to run
    there."""
    CALLS[threading.get_ident()] += 1
    if _counts is not None:
        CALLER.set(callers(inspect.currentframe()))
        if time.time() - _counts.since >= EVERY_S:
            _counts.write()


def flush() -> None:
    """Write what is not written yet, as a program does when it ends."""
    if _counts is not None:
        _counts.write()


def _forked() -> None:
    """A child starts at nothing, since its parent writes what was counted before the fork."""
    global _counts
    _counts = None


atexit.register(flush)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forked)
