from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, cast

from hooks.memory.records import CODEX_TYPES, TranscriptRecord, TurnState, is_copilot_type, normalize_entries
from hooks.memory.transcript_reader import detect_transcript_format, iter_transcript_entries


def _anchor(handle: BinaryIO, offset: int) -> str:
    handle.seek(max(0, offset - 64))
    return handle.read(min(offset, 64)).hex()


def _array_complete(path: Path) -> bool:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        while end:
            start = max(0, end - 4096)
            handle.seek(start)
            tail = handle.read(end - start).rstrip()
            if tail:
                return tail.endswith(b"]")
            end = start
    return False


class ConversationCheckpoint:
    def __init__(self, path: Path, handle: BinaryIO, saved: dict[str, Any], storage: Path) -> None:
        self.path = path
        self.storage = storage
        self.handle = handle
        self.stat = os.fstat(handle.fileno())
        offset = saved.get("offset", 0)
        same = (
            saved.get("device") == self.stat.st_dev
            and saved.get("inode") == self.stat.st_ino
            and offset <= self.stat.st_size
            and saved.get("anchor") == _anchor(handle, offset)
            and (saved.get("size") != self.stat.st_size or saved.get("mtime") == self.stat.st_mtime_ns)
        )
        self.saved = saved if same else {}
        self.state = self.saved.setdefault("state", {})
        self.offset = offset if same else 0
        self.fmt = self.saved.get("format", "")
        self.detected = bool(self.saved.get("format"))
        handle.seek(self.offset)

    def lines(self) -> Iterator[str]:
        while raw := self.handle.readline():
            if not raw.endswith(b"\n"):
                try:
                    json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    break
            yield raw.decode("utf-8", errors="replace")
            self.offset = self.handle.tell()

    def entries(self) -> Iterator[object]:
        if self.offset == 0:
            self.handle.seek(0)
            while char := self.handle.read(1):
                if not char.isspace():
                    break
            self.saved["array"] = char == b"["
            self.handle.seek(0)
        if self.saved.get("array"):
            if self.offset == 0 and _array_complete(self.path):
                yield from iter_transcript_entries(self.path)
                self.offset = self.stat.st_size if _array_complete(self.path) else 0
            return
        for line in self.lines():
            try:
                entry = json.loads(line)
                if isinstance(entry, dict):
                    kind = cast(dict[str, Any], entry).get("type")
                    self.detected |= kind in CODEX_TYPES or kind in ("user", "assistant") or is_copilot_type(kind)
                yield entry
            except ValueError:
                yield None

    def records(self) -> Iterator[TranscriptRecord]:
        if not self.fmt:
            self.fmt = detect_transcript_format(self.path)
        turn = TurnState.from_dict(self.saved.get("turn", {}))
        yield from normalize_entries(self.fmt, self.entries(), turn)
        self.saved["turn"] = turn.to_dict()

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.saved,
            "device": self.stat.st_dev,
            "inode": self.stat.st_ino,
            "size": self.stat.st_size,
            "mtime": self.stat.st_mtime_ns,
            "offset": self.offset,
            "anchor": _anchor(self.handle, self.offset),
            "format": self.fmt if self.detected or self.saved.get("array") else "",
        }


@contextmanager
def conversation_checkpoint(path: str | Path, consumer: str) -> Generator[ConversationCheckpoint]:
    from hooks.config import AGENTIHOOKS_HOME

    source = Path(path).resolve()
    root = Path(AGENTIHOOKS_HOME) / "transcript-checkpoints"
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{consumer}:{source}".encode()).hexdigest()
    state_path = root / f"{key}.json"
    with (root / f"{key}.lock").open("a") as lock, source.open("rb") as handle:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            saved = json.loads(state_path.read_text())
        except (OSError, ValueError):
            saved = {}
        checkpoint = ConversationCheckpoint(
            source, handle, cast(dict[str, Any], saved) if isinstance(saved, dict) else {}, state_path
        )
        yield checkpoint
        temporary = state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(checkpoint.snapshot()))
        temporary.replace(state_path)
