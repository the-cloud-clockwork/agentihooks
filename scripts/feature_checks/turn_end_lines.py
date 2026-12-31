from __future__ import annotations

import builtins
import io
import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm.naming import build


def _entry(role: str, text: str) -> bytes:
    return (
        json.dumps(
            {
                "type": role,
                "timestamp": "2026-12-30T00:00:00Z",
                "message": {"content": [{"type": "text", "text": text}]},
            }
        )
        + "\n"
    ).encode()


def _run(job: str, path: Path, home: Path) -> dict[str, Any]:
    from hooks import config

    session = build("engineer", "a1b2c3", 1)
    with ExitStack() as stack:
        stack.enter_context(patch.object(config, "AGENTIHOOKS_HOME", home))
        if job == "brain_writer":
            from hooks.context import brain_writer_hook as writer

            stack.enter_context(patch.object(config, "BRAIN_WRITER_ENABLED", True))
            stack.enter_context(patch.object(config, "BRAIN_WRITER_OUTBOX", home / "outbox"))
            stack.enter_context(patch.object(writer, "_drain_outbox", return_value=0))
            publish = stack.enter_context(patch.object(writer, "_publish_to_http", return_value=(2, [])))
            stack.enter_context(patch("hooks.context.project_sessions.marker_scope", return_value=None))
            cast(Any, writer).write_markers(session, str(path))
            return {"markers": publish.call_args.args[0]} if publish.called else {}
        if job == "auto_save":
            from hooks.memory.auto_save import auto_save_session

            store = stack.enter_context(patch("hooks.memory.store.MemoryStore"))
            auto_save_session(session, str(path))
            return store.return_value.save.call_args.kwargs if store.return_value.save.called else {}
        from hooks.hook_manager import notify_on_error

        stack.enter_context(
            patch("hooks.integrations.mailer.scan_for_config_files", return_value=({"test": True}, None))
        )
        send = stack.enter_context(
            patch(
                "hooks.integrations.mailer.send_error_notification",
                return_value=SimpleNamespace(success=True, recipients_count=0),
            )
        )
        notify_on_error(str(path))
        return dict(send.call_args.kwargs) if send.called else {}


class _Reads:
    def __init__(self, handle: Any, counts: list[int]) -> None:
        self.handle = handle
        self.counts = counts

    def __getattr__(self, name: str) -> Any:
        return getattr(self.handle, name)

    def __enter__(self) -> _Reads:
        self.handle.__enter__()
        return self

    def __exit__(self, *args: Any) -> Any:
        return self.handle.__exit__(*args)

    def read(self, *args: Any) -> Any:
        data = self.handle.read(*args)
        self.counts.append(len(data))
        return data

    def readline(self, *args: Any) -> Any:
        data = self.handle.readline(*args)
        self.counts.append(len(data))
        return data

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        data = self.readline()
        if not data:
            raise StopIteration
        return data


def _second_turn(job: str, root: Path) -> bool:
    root.mkdir()
    path = root / "conversation.jsonl"
    with path.open("wb") as handle:
        handle.write(_entry("user", "Task"))
        handle.write(_entry("assistant", "Error: first\n<!-- @lesson -->Old lesson<!-- @/lesson -->"))
        filler = _entry("assistant", "x" * 8192)
        for _ in range(128):
            handle.write(filler)
    home = root / "state"
    if not _run(job, path, home):
        return False
    appended = _entry("assistant", "Error: second\n<!-- @lesson -->New lesson<!-- @/lesson -->\nFinished")
    with path.open("ab") as handle:
        handle.write(appended)
    counts: list[int] = []
    original = cast(Callable[..., Any], io.open)

    def counted(file: Any, *args: Any, **kwargs: Any) -> Any:
        handle = original(file, *args, **kwargs)
        return _Reads(handle, counts) if file == path or file == str(path) else handle

    with patch.object(io, "open", counted), patch.object(builtins, "open", counted):
        actual = _run(job, path, home)
    return bool(actual) and 0 < sum(counts) <= len(appended) * 3 + 8192 and actual == _run(job, path, root / "fresh")


def holds() -> bool:
    with TemporaryDirectory(prefix="turn-end-appended-lines-") as folder:
        return all(_second_turn(job, Path(folder) / job) for job in ("brain_writer", "notify_on_error", "auto_save"))
