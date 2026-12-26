"""Live check that the newest copy of the message server and its age can be read from the restore line, played on a
made up server that answers each read late once. No connection is opened, no program is started and no login is read."""

import os
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

STREAM = "KV_probe"
LIVE = "nats://live.invalid"
RESTORED = "nats://restored.invalid"
NOW = 1_800_000_000
HOUR = 3600


class _Objects:
    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}

    def write(self, key: str, data: bytes) -> None:
        self.held[key] = data

    def size(self, key: str) -> int | None:
        return len(self.held[key]) if key in self.held else None

    def read(self, key: str, start: int, length: int) -> bytes:
        return self.held[key][start : start + length]

    def keys(self, prefix: str) -> list[str]:
        return [key for key in self.held if key.startswith(prefix)]


class _Late:
    """One stream on a server whose first answer about it and about each record comes too late."""

    def __init__(self, messages: int) -> None:
        self.messages = messages
        self.asked: set[int] = set()

    def _info(self) -> Any:
        from nats.js import api

        state = SimpleNamespace(messages=self.messages, first_seq=1, last_seq=self.messages)
        return SimpleNamespace(config=api.StreamConfig(name=STREAM), state=state, created=None)

    async def stream_info(self, name: str) -> Any:
        if 0 not in self.asked:
            self.asked.add(0)
            raise TimeoutError
        return self._info()

    async def streams_info(self, offset: int) -> list[Any]:
        return [] if offset else [self._info()]

    async def consumers_info(self, stream: str, offset: int) -> list[Any]:
        return []

    async def get_msg(self, stream: str, seq: int, subject: str, next: bool) -> Any:
        from nats.js import api, errors

        if seq not in self.asked:
            self.asked.add(seq)
            raise TimeoutError
        if seq > self.messages:
            raise errors.NotFoundError
        return api.RawStreamMsg(subject=f"$KV.probe.{seq}", seq=seq, data=b"")


def _last_line(objects: _Objects, command: str, at: int, live: int, restored: int) -> str:
    """The last line of the command at a moment, with so many messages on the live and on the restored server."""
    from scripts import bus_backup
    from scripts.events.config import URL_ENV
    from scripts.swarm_v2 import backup_jetstream

    held = {LIVE: live, RESTORED: restored}

    async def session(server: backup_jetstream.Server, work: Callable[[Any], Awaitable[Any]]) -> Any:
        return await work(SimpleNamespace(js=_Late(held[server.url])))

    @contextmanager
    def throwaway() -> Generator[str]:
        yield RESTORED

    out = StringIO()
    with (
        patch.dict(os.environ, {URL_ENV: LIVE, bus_backup.STREAMS: STREAM}),
        patch.object(bus_backup, "time", SimpleNamespace(time=lambda: at)),
        patch.object(bus_backup, "credentials_from", return_value=None),
        patch.object(bus_backup, "_program", return_value=""),
        patch.object(bus_backup, "_objects", return_value=objects),
        patch.object(bus_backup, "_throwaway", throwaway),
        patch.object(backup_jetstream, "_session", session),
        patch.object(backup_jetstream, "restore"),
        redirect_stdout(out),
        redirect_stderr(StringIO()),
    ):
        bus_backup.main([command])
    return out.getvalue().splitlines()[-1]


def _age(line: str) -> float:
    taken = datetime.strptime(line.split()[1], "%Y-%m-%dT%H%M%SZ").replace(tzinfo=UTC)
    return NOW - taken.timestamp()


def told() -> bool:
    """Whether the newest proven copy is the one restored, its line gives its age and counts, and a later copy that
    lost a message ends as failed and never stands for the newest."""
    objects = _Objects()
    older = _last_line(objects, "run", NOW - 7 * HOUR, 2, 2)
    newest = _last_line(objects, "run", NOW - HOUR, 3, 3)
    lossy = _last_line(objects, "run", NOW, 4, 3)
    kept = _last_line(objects, "check", NOW, 0, 3)
    good = older.startswith("OK ") and newest.endswith(" restored, 1 streams, 3 messages")
    return good and lossy.startswith("FAILED: ") and kept == newest and _age(kept) == HOUR
