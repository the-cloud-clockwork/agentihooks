"""Counts what a process asks the message servers for, by the function that asks and the subject it asks about.

The hive service starts it when AGENTIHOOKS_BUS_COUNTS names a file, which gets one JSON line every EVERY_S seconds. A
line names its process, so the counts of a service that restarts often stand side by side.
"""

import inspect
import json
import os
import re
import sys
import threading
import time
from collections import OrderedDict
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


class RequestCounts:
    def __init__(self) -> None:
        self._lock = threading.Lock()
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


def start(path: str) -> None:
    """Count this process's requests from now on and append them to path; an empty path counts nothing."""
    global _counts
    if path and _counts is None:
        _counts = RequestCounts()
        threading.Thread(target=_write, args=(_counts, Path(path)), name="bus-counts", daemon=True).start()


def attach(client: Any) -> None:
    if _counts is not None:
        _counts.attach(client)


def called() -> None:
    """Name the function that calls the bus for the coroutine it is about to run there."""
    if _counts is not None:
        CALLER.set(callers(inspect.currentframe()))


def _write(counts: RequestCounts, path: Path) -> None:
    from scripts.scheduler.process_timer import wait as scheduled_wait

    started = since = time.time()
    while True:
        scheduled_wait(EVERY_S)
        since = write(counts, path, started, since)


def write(counts: RequestCounts, path: Path, started: float, since: float) -> float:
    """Append what was counted since the moment since, and answer the moment the next line begins at."""
    now = time.time()
    line: dict[str, Any] = {"pid": os.getpid(), "started": started, "from": since, "to": now, "rows": counts.take()}
    try:
        with path.open("a") as out:
            out.write(json.dumps(line) + "\n")
    except OSError as error:
        print(f"bus: the request counts were not written to {path}: {error}", file=sys.stderr)
    return now
