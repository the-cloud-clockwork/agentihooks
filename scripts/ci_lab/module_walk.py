"""The closure of every module of a tree, kept in a folder between runs over trees of the same content.

Naming or storing the stats record of a test file that reaches a module loaded under a computed name needs that closure,
and walking it parses every module. A walk is kept under a name that covers all it reads: the content of each tracked
file, the module names, the code that walks and the Python version. A tree that differs in any of them, as another
commit does, walks for itself, but parses only the files it holds no facts for: what the walk reads from one source file
is kept too, under the file's content and package, the code and the Python version. What the tree makes of the facts is
never kept with them.
"""

import ast
import hashlib
import json
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.ci_lab.pass_times import step
from scripts.ci_mutation import scope, stats_cache
from scripts.ci_mutation.stats_cache import (
    Facts,
    Matches,
    Scan,
    StatsInputs,
    named_files,
    runtime_digest,
    scanned,
    source_facts,
)
from scripts.ci_mutation.stats_dependencies import digest  # pyright: ignore[reportUnknownVariableType]

__all__ = ["FACTS", "SUFFIX", "KeptInputs"]

SUFFIX = ".walk"
KEPT = 4
FACTS = "modules.facts"
FACTS_DAYS = 7
FACTS_BYTES = 64 * 1024 * 1024
DAY_SECONDS = 86400
WILDCARD = re.compile(r"[*?\[\]]")
WALKERS = tuple(Path(str(name)) for name in (__file__, scope.__file__, stats_cache.__file__))


def today() -> int:
    """Return the number of the day."""
    return int(time.time() // DAY_SECONDS)


def reader() -> str:
    """Name what reads a source file: the code that walks and the Python version."""
    return digest([sys.version, [hashlib.sha256(path.read_bytes()).hexdigest() for path in WALKERS]])


def write_whole(file: Path, text: str) -> None:
    """Write a file whole, since other units of the pod read the folder."""
    staging = file.with_name(f"{file.name}.{uuid.uuid4().hex}")
    staging.write_text(text)
    staging.replace(file)


def decoded(text: str) -> Facts | None:
    """Return the facts a line holds, or None when it is broken."""
    try:
        names, loaded, texts, scans, computed = json.loads(text)
        calls = tuple(Scan(kind, tuple(folders), packaged, pattern) for kind, folders, packaged, pattern in scans)
        return Facts(tuple(names), tuple(loaded), tuple(texts), calls, computed)
    except (ValueError, TypeError):
        return None


def alike(scan: Scan, names: Iterable[str], resources: dict[str, set[str]]) -> Scan:
    """Return the one scan that stands for all that find the same files of this tree as the scan of a source file that
    imports names: only the folders the tree has, whether it lists modules and its pattern decide what it finds."""
    folders = {*scan.folders, *(name.replace(".", "/") + "/" for name in (names if scan.packaged else ()))}
    kind = "iter_modules" if scan.kind in ("iter_modules", "walk_packages") else "glob"
    return Scan(kind, tuple(sorted(folder for folder in folders if folder in resources)), False, scan.pattern)


def found_by(scan: Scan, resources: dict[str, set[str]], endings: dict[str, set[str]]) -> set[str]:
    """Return the files of the tree a scan `alike` gave may find. A pattern that may meet any file is tried on those
    alone that end as it does after its last wildcard: endings holds every file under "" and keeps those of each."""
    if scan.folders or scan.pattern is None:
        return stats_cache.matched(scan, frozenset(), resources)
    ending = WILDCARD.split(scan.pattern)[-1]
    if ending not in endings:
        endings[ending] = {path for path in endings[""] if path.endswith(ending)}
    return stats_cache.matched(scan, frozenset(), {"": endings[ending]})


class KeptFacts:
    """The facts of source files in one file, a line each: the name of what they were read from, the day a walk last
    used them and the facts. Of two units that save in the same moment the last one wins; what is lost is parsed again."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.reader = reader()
        self.day = today()
        self.used: set[str] = set()
        self.changed = False
        self.lines = self._held()

    def _held(self) -> dict[str, tuple[int, str]]:
        """Return the day and the facts of each line the file holds now."""
        try:
            rows = [line.split(" ", 2) for line in self.file.read_text().split("\n")]
        except (FileNotFoundError, UnicodeDecodeError):
            return {}
        return {row[0]: (int(row[1]), row[2]) for row in rows if len(row) == 3 and row[1].isdecimal()}

    def of(self, root: Path, path: str, fingerprint: str | None) -> tuple[str, Facts]:
        """Return the facts of a source file whose sha256 was fingerprint, with the sha256 of the text they are from."""
        package = Path(path).parent
        name = self._name(fingerprint, package)
        day, text = self.lines.get(name, (self.day, ""))
        facts = decoded(text)
        if fingerprint is None or facts is None:
            content = (root / path).read_bytes()
            fingerprint = hashlib.sha256(content).hexdigest()
            facts = source_facts(content.decode(), package.parts)
            name, day, text = self._name(fingerprint, package), -1, json.dumps(facts)
        self._use(name, day, text)
        return fingerprint, facts

    def value(self, name: str, read: Callable[[], Any], sound: Callable[[Any], bool]) -> Any:
        """Return the JSON value kept under a name that covers all that decides it, or read it when the file holds no
        sound one."""
        day, text = self.lines.get(name, (self.day, ""))
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if not sound(value):
            value = read()
            day, text = -1, json.dumps(value)
        self._use(name, day, text)
        return value

    def _use(self, name: str, day: int, text: str) -> None:
        """Hold a line as used today; one last used on another day, or new, makes the file worth saving."""
        self.changed = self.changed or day != self.day
        self.lines[name] = (self.day, text)
        self.used.add(name)

    def _name(self, fingerprint: str | None, package: Path) -> str:
        """Name the facts by all that decides them."""
        return hashlib.sha256(f"{self.reader} {fingerprint} {package}".encode()).hexdigest()

    def save(self) -> None:
        """Write the lines when one is new or used on another day, with those other units wrote meanwhile: the ones of
        this walk first and then the last used, without those no walk used for FACTS_DAYS and none beyond FACTS_BYTES."""
        if not self.changed:
            return
        held = self.lines | self._held() | {name: self.lines[name] for name in self.used}
        lines: list[str] = []
        size = 0
        for name, (day, text) in sorted(
            held.items(), key=lambda item: (item[0] in self.used, item[1][0]), reverse=True
        ):
            line = f"{name} {day} {text}\n"
            size += len(line)
            if self.day - day > FACTS_DAYS or size > FACTS_BYTES:
                break
            lines.append(line)
        write_whole(self.file, "".join(lines))


@dataclass
class KeptInputs(StatsInputs):
    """Stats inputs that read the walk over every module from folder, when it holds the one of this tree's content,
    and keep it there otherwise. Without a folder each object walks for itself."""

    folder: Path | None = None

    @step("every module")
    def every_module(self) -> dict[str, str]:
        """Return the unmeasured closure of every module, walked once per content."""
        if self.modules_closure is None and self.folder is not None:
            content = self._content()
            file = self.folder / f"{self._name(content)}{SUFFIX}"
            if not self._take(file):
                self._read(content, self.folder / FACTS)
                closure = super().every_module()
                if all(content[path] == fingerprint for path, fingerprint in closure.items()):
                    self._keep(file, closure)
        return super().every_module()

    @step("module facts")
    def _read(self, content: dict[str, str | None], file: Path) -> None:
        """Read each module into the records the walk takes, parsing those alone whose facts file does not hold and
        matching the scans that find the same files once."""
        kept = KeptFacts(file)
        every = set(self.modules.values())
        matches: Matches = {}
        endings = {"": set[str]().union(*self.resources.values())}
        for path in sorted(every - self.records[False].keys()):
            fingerprint, facts = kept.of(self.root, path, content[path])
            found = named_files(facts, self.modules, self.resources)
            unresolved: list[ast.AST] = [ast.Pass()] if facts.computed else []
            self.records[False][path] = (fingerprint, found | every if facts.computed else found, unresolved)
            scans = {alike(scan, facts.names, self.resources) for scan in facts.scans}
            for scan in scans:
                if (scan, frozenset()) not in matches:
                    matches[scan, frozenset()] = found_by(scan, self.resources, endings)
            self.discovered[path] = scanned(scans, (), self.resources, matches)
        kept.save()

    @step("tree hashes")
    def _content(self) -> dict[str, str | None]:
        """Return the sha256 of every file the walk can reach, None for one that is missing."""
        paths = set(self.modules.values()).union(*self.resources.values())
        return {path: runtime_digest(self.root, path) for path in sorted(paths)}

    def _name(self, content: dict[str, str | None]) -> str:
        """Name the walk by all that decides it."""
        return digest([reader(), sorted(self.modules.items()), content])

    @step("kept walk")
    def _take(self, file: Path) -> bool:
        """Read the walk file holds into this object; False without one or when it is broken."""
        try:
            kept = json.loads(file.read_text())
        except (FileNotFoundError, ValueError):
            return False
        paths: list[str] = kept["paths"]
        sets: list[set[str]] = [{paths[index] for index in indexes} for indexes in kept["sets"]]
        every = set(self.modules.values())
        whole: dict[int, set[str]] = {}
        closure: dict[str, str] = {}
        for path, (fingerprint, reached, dynamic, found) in kept["files"].items():
            if dynamic and reached not in whole:
                whole[reached] = sets[reached] | every
            unresolved: list[ast.AST] = [ast.Pass()] if dynamic else []
            self.records[False][path] = (fingerprint, whole[reached] if dynamic else sets[reached], unresolved)
            if found is not None:
                self.discovered[path] = sets[found]
            closure[path] = fingerprint
        self.modules_closure = closure
        return True

    @step("walk saved")
    def _keep(self, file: Path, closure: dict[str, str]) -> None:
        """Write the walk whole, since other units of the pod read the folder, and drop all but the newest KEPT."""
        every = set(self.modules.values())
        numbers: dict[frozenset[str], int] = {}
        rows: dict[str, tuple[str, int, bool, int | None]] = {}
        for path, fingerprint in sorted(closure.items()):
            _, reached, unresolved = self.records[False][path]
            own = frozenset(reached - every if unresolved else reached)
            found = self.discovered.get(path)
            place = None if found is None else numbers.setdefault(frozenset(found), len(numbers))
            rows[path] = (fingerprint, numbers.setdefault(own, len(numbers)), bool(unresolved), place)
        paths = sorted(set[str]().union(*numbers))
        index = {path: number for number, path in enumerate(paths)}
        sets = [sorted(index[path] for path in members) for members in numbers]
        write_whole(file, json.dumps({"paths": paths, "sets": sets, "files": rows}))
        for old in sorted(self._walks(file.parent), reverse=True)[KEPT:]:
            old[1].unlink(missing_ok=True)

    @staticmethod
    def _walks(folder: Path) -> Iterator[tuple[int, Path]]:
        """Give each kept walk of the folder with the time it was written, but one another unit drops meanwhile."""
        for path in folder.glob(f"*{SUFFIX}"):
            with suppress(FileNotFoundError):
                yield path.stat().st_mtime_ns, path
