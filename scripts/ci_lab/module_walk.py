"""The closure of every module of a tree, kept in a folder between runs over trees of the same content.

Naming or storing the stats record of a test file that reaches a module loaded under a computed name needs that closure,
and walking it parses every module. A walk is kept under a name that covers all it reads: the content of each tracked
file, the module names, the code that walks and the Python version. A tree that differs in any of them, as another
commit does, walks for itself.
"""

import ast
import hashlib
import json
import sys
import uuid
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from scripts.ci_mutation import scope, stats_cache
from scripts.ci_mutation.stats_cache import StatsInputs, runtime_digest
from scripts.ci_mutation.stats_dependencies import digest  # pyright: ignore[reportUnknownVariableType]

__all__ = ["SUFFIX", "KeptInputs"]

SUFFIX = ".walk"
KEPT = 4
WALKERS = tuple(Path(str(name)) for name in (__file__, scope.__file__, stats_cache.__file__))


@dataclass
class KeptInputs(StatsInputs):
    """Stats inputs that read the walk over every module from folder, when it holds the one of this tree's content,
    and keep it there otherwise. Without a folder each object walks for itself."""

    folder: Path | None = None

    def every_module(self) -> dict[str, str]:
        """Return the unmeasured closure of every module, walked once per content."""
        if self.modules_closure is None and self.folder is not None:
            content = self._content()
            file = self.folder / f"{self._name(content)}{SUFFIX}"
            if not self._take(file):
                closure = super().every_module()
                if all(content[path] == fingerprint for path, fingerprint in closure.items()):
                    self._keep(file, closure)
        return super().every_module()

    def _content(self) -> dict[str, str | None]:
        """Return the sha256 of every file the walk can reach, None for one that is missing."""
        paths = set(self.modules.values()).union(*self.resources.values())
        return {path: runtime_digest(self.root, path) for path in sorted(paths)}

    def _name(self, content: dict[str, str | None]) -> str:
        """Name the walk by all that decides it."""
        code = [hashlib.sha256(path.read_bytes()).hexdigest() for path in WALKERS]
        return digest([sys.version, code, sorted(self.modules.items()), content])

    def _take(self, file: Path) -> bool:
        """Read the walk file holds into this object; False without one."""
        try:
            kept = json.loads(file.read_text())
        except FileNotFoundError:
            return False
        paths: list[str] = kept["paths"]
        sets: list[set[str]] = [{paths[index] for index in indexes} for indexes in kept["sets"]]
        every = set(self.modules.values())
        whole: dict[int, set[str]] = {}
        closure: dict[str, str] = {}
        for path, (fingerprint, reached, dynamic, found) in zip(paths, kept["files"], strict=False):
            if dynamic and reached not in whole:
                whole[reached] = sets[reached] | every
            unresolved: list[ast.AST] = [ast.Pass()] if dynamic else []
            self.records[False][path] = (fingerprint, whole[reached] if dynamic else sets[reached], unresolved)
            if found is not None:
                self.discovered[path] = sets[found]
            closure[path] = fingerprint
        self.modules_closure = closure
        return True

    def _keep(self, file: Path, closure: dict[str, str]) -> None:
        """Write the walk whole, since other units of the pod read the folder, and drop all but the newest KEPT."""
        every = set(self.modules.values())
        numbers: dict[frozenset[str], int] = {}
        rows: list[tuple[str, int, bool, int | None]] = []
        for path, fingerprint in closure.items():
            _, reached, unresolved = self.records[False][path]
            own = frozenset(reached - every if unresolved else reached)
            found = self.discovered.get(path)
            place = None if found is None else numbers.setdefault(frozenset(found), len(numbers))
            rows.append((fingerprint, numbers.setdefault(own, len(numbers)), bool(unresolved), place))
        paths = list(dict.fromkeys([*closure, *sorted(set[str]().union(*numbers))]))
        index = {path: number for number, path in enumerate(paths)}
        sets = [sorted(index[path] for path in members) for members in numbers]
        staging = file.with_name(f"{file.name}.{uuid.uuid4().hex}")
        staging.write_text(json.dumps({"paths": paths, "sets": sets, "files": rows}))
        staging.replace(file)
        for old in sorted(self._walks(file.parent), reverse=True)[KEPT:]:
            old[1].unlink(missing_ok=True)

    @staticmethod
    def _walks(folder: Path) -> Iterator[tuple[int, Path]]:
        """Give each kept walk of the folder with the time it was written, but one another unit drops meanwhile."""
        for path in folder.glob(f"*{SUFFIX}"):
            with suppress(FileNotFoundError):
                yield path.stat().st_mtime_ns, path
