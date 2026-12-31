import hashlib
import json
import logging
import os
import threading
import uuid
from collections.abc import Callable, Generator, Iterable, Mapping
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Protocol, cast

from .entry import Entry
from .fragments import document  # pyright: ignore[reportUnknownVariableType]

behind = 8
SERVER_CHANGES = 200


class Kept(Protocol):
    """What a host copy stores of an entry."""

    @property
    def generation(self) -> int: ...

    @property
    def pieces(self) -> Iterable[str]: ...


def folder(environ: Mapping[str, str]) -> Path:
    """The folder of this host's entries."""
    home = environ.get("AGENTIHOOKS_HOME")
    return (Path(home) if home else Path.home() / ".agentihooks") / "ledger-entries"


def path(held: Path, key: tuple[str, str]) -> Path:
    return held / (hashlib.sha256(json.dumps(key).encode()).hexdigest()[:32] + ".entry")


def read(file: Path, generation: int) -> tuple[int, Entry] | None:
    try:
        with file.open("rb") as stream:
            held = int(stream.readline())
            if held > generation:
                return None
            state = json.loads(stream.read())
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    fragments = document(state)
    return held, Entry(held, None, fragments.value, fragments)


def write(file: Path, generation: int, text: Iterable[str]) -> None:
    """Replace file with generation and the pieces of text once every piece is stored; a cut write changes nothing."""
    staged = file.with_name(file.name + uuid.uuid4().hex)
    with suppress(OSError):
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(str(generation).encode() + b"\n")
                stream.writelines(piece.encode() for piece in text)
            os.replace(staged, file)
        finally:
            with suppress(OSError):
                staged.unlink()


@contextmanager
def saved_every(generations: int) -> Generator[None]:
    """Within it this process saves a copy once it is this many generations old."""
    global behind
    before, behind = behind, generations
    try:
        yield
    finally:
        behind = before


def failed(saved: Future[None]) -> None:
    """Log the error a host copy operation behind a reply ended with."""
    if error := saved.exception():
        logging.getLogger(__name__).error("ledger host copy failed: %s", error, exc_info=error)


class Copies:
    """This host's copies of the ledgers of one database, and the generation each copy was last read or written at."""

    def __init__(self, held: Path, database: str) -> None:
        self.held = held
        self.database = database
        self.generations: dict[str, int] = {}
        self.worker: Executor | None = None
        self._writes = threading.Lock()
        self._guard = threading.Lock()
        self._pending: dict[str, list[tuple[Kept, bool]]] = {}

    def run(self, operation: Callable[..., None], *args: object) -> None:
        worker = self.worker
        if worker is None:
            operation(*args)
            return
        with self._guard:
            if operation == self.keep:
                slug, entry, whole = cast(tuple[str, Kept, bool], args)
                pending = self._pending.get(slug)
                if pending is not None:
                    previous, was_whole = pending[0]
                    pending[0] = (previous if previous.generation > entry.generation else entry, whole or was_whole)
                    return
                pending = [(entry, whole)]
                self._pending[slug] = pending
                future = worker.submit(self._save, slug, pending)
            else:
                self._pending.clear()
                future = worker.submit(operation, *args)
        future.add_done_callback(failed)

    def _save(self, slug: str, pending: list[tuple[Kept, bool]]) -> None:
        with self._guard:
            if self._pending.get(slug) is pending:
                del self._pending[slug]
            entry, whole = pending.pop()
        self.keep(slug, entry, whole)

    def adopt(self, slug: str, generation: int) -> Entry | None:
        """The copy of the ledger when it is no newer than generation."""
        copy = read(path(self.held, (self.database, slug)), generation)
        if copy is None:
            return None
        with self._guard:
            self.generations[slug] = max(copy[0], self.generations.get(slug, copy[0]))
        return copy[1]

    def keep(self, slug: str, entry: Kept, whole: bool) -> None:
        """Store entry as the copy after a whole load, or once the copy is behind generations old. One with nothing to
        store waits for no save of another thread."""
        with self._guard:
            saved = self.generations.get(slug, entry.generation)
        if not whole and entry.generation - saved < behind:
            return
        with self._writes:
            with self._guard:
                previous = self.generations.get(slug, entry.generation)
            if entry.generation < previous:
                return
            if whole or entry.generation - previous >= behind:
                write(path(self.held, (self.database, slug)), entry.generation, entry.pieces)
                with self._guard:
                    self.generations[slug] = max(entry.generation, self.generations.get(slug, entry.generation))

    def drop(self, slug: str) -> None:
        path(self.held, (self.database, slug)).unlink(missing_ok=True)

    def purge(self, slug: str) -> None:
        """Drop the copy now, and again behind the queued saves, one of which could write it back."""
        self.drop(slug)
        if self.worker is not None:
            self.run(self.drop, slug)


@contextmanager
def saved_behind(copies: Copies | None) -> Generator[Executor]:
    """Within it copies are saved and dropped on the one worker this yields, in order; the queued ones finish before it
    ends."""
    with ThreadPoolExecutor(1, thread_name_prefix="ledger-copy") as worker:
        if copies is not None:
            copies.worker = worker
        try:
            yield worker
        finally:
            if copies is not None:
                copies.worker = None
