"""What keying the tests reads from each source file, kept by the file's content.

Every head keys its tests on the functions, the class bodies and the imports of about two thousand source files and the
test modules, though few of them differ from the head before. What is read from a file is kept in a folder under the
file's content, the package its imports are resolved in, the code that reads it and the Python version, so the pass of
the scheduler and the child processes beside it parse a file again only when its text is new.
"""

import hashlib
import json
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, cast

from scripts import dep_manifest
from scripts.ci_lab.module_walk import KeptFacts
from scripts.ci_mutation import scope

__all__ = ["READERS", "SOURCES", "Sources", "folder", "kept_in"]

SOURCES = "sources.facts"
READERS = tuple(Path(str(name)) for name in (__file__, dep_manifest.__file__, scope.__file__))
_folder: ContextVar[Path | None] = ContextVar("folder", default=None)


@contextmanager
def kept_in(walks: Path | None) -> Generator[None]:
    """Keep what the block reads from source files in walks when it names a folder, on this thread alone."""
    token = _folder.set(walks)
    try:
        yield
    finally:
        _folder.reset(token)


def folder() -> Path | None:
    """Return the folder the block around this call keeps the facts of source files in, if any."""
    return _folder.get()


def _text(content: bytes) -> str:
    """Return a source file's text the way the manifest's change reader decodes it."""
    return content.decode(errors="replace")


def _names(value: object) -> bool:
    """Return whether a kept value has the shape `Sources.imports` gives."""
    return isinstance(value, list) and all(isinstance(each, str) for each in cast("list[object]", value))


def _functions(value: object) -> bool:
    """Return whether a kept value has the shape `Sources.functions` gives, which always names the module itself."""
    pair = cast("list[object]", value) if isinstance(value, list) else []
    if len(pair) != 2 or not isinstance(pair[0], dict) or not _names(pair[1]):
        return False
    hashes, ambient = cast("dict[str, object]", pair[0]), cast("list[str]", pair[1])
    return _names(list(hashes.values())) and dep_manifest.MODULE in hashes and dep_manifest.MODULE in ambient


class Sources:
    """The facts of source files, each read once per object and, with a folder, once per content until no head used it
    for as long as `KeptFacts` keeps a line."""

    def __init__(self, folder: Path | None = None) -> None:
        self.known: dict[str, Any] = {}
        self.kept: KeptFacts | None = None
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            self.kept = KeptFacts(folder / SOURCES)
        self.reader = " ".join([sys.version, *(hashlib.sha256(path.read_bytes()).hexdigest() for path in READERS)])

    def functions(self, content: bytes) -> tuple[dict[str, str], list[str]]:
        """Return the hash of every function and class of a source and of its module level code, by name, and the names
        whose code runs while the module loads."""

        def read() -> list[Any]:
            source = _text(content)
            return [dep_manifest.unit_hashes(source), sorted(dep_manifest.ambient_units(source))]

        hashes, ambient = self._read(self._name("functions", content, ()), read, _functions)
        return hashes, ambient

    def imports(self, content: bytes, package: tuple[str, ...]) -> list[str]:
        """Return the names a source imports in the package, sorted; a source that does not parse raises SyntaxError."""
        name = self._name("imports", content, package)
        return self._read(name, lambda: sorted(scope.imported_names(_text(content), package)), _names)

    def save(self) -> None:
        """Write what was read to the folder, when there is one."""
        if self.kept is not None:
            self.kept.save()

    def _name(self, kind: str, content: bytes, package: tuple[str, ...]) -> str:
        """Name a fact by all that decides it."""
        found = [self.reader, kind, hashlib.sha256(content).hexdigest(), list(package)]
        return hashlib.sha256(json.dumps(found).encode()).hexdigest()

    def _read(self, name: str, read: Callable[[], Any], sound: Callable[[Any], bool]) -> Any:
        """Return the fact of the name, read anew when neither this object nor the folder holds a sound one."""
        if name not in self.known:
            self.known[name] = read() if self.kept is None else self.kept.value(name, read, sound)
        return self.known[name]
