import ast
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import PurePosixPath

from scripts.ci_lab.objects import Objects, unit_path
from scripts.ci_lab.units import Unit

KEPT_SOURCES = 8192
LONGEST_PATH = 4096
_kept: dict[bytes, frozenset[str]] = {}


def _strings(content: bytes) -> frozenset[str]:
    """Return the strings of a source that can name a path, kept in memory by content, since few sources change between
    two heads."""
    key = hashlib.sha256(content).digest()
    found = _kept.get(key)
    if found is None:
        try:
            nodes = list(ast.walk(ast.parse(content)))
        except SyntaxError:
            nodes = []
        values = {node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        paths = (value.replace("\\", "/").removeprefix("./").rstrip("/") for value in values)
        found = frozenset(path for path in paths if "\n" not in path and len(path) <= LONGEST_PATH)
        if len(_kept) >= KEPT_SOURCES:
            _kept.clear()
        _kept[key] = found
    return found


class NamedInputs:
    def __init__(self, tree: Mapping[str, bytes], blobs: Mapping[str, str]) -> None:
        self.tree = tree
        self.blobs = blobs
        self.folders = {str(parent) for path in blobs for parent in PurePosixPath(path).parents}
        self.cache: dict[str, str] = {}
        self.named: dict[str, dict[str, str]] = {}

    def of(self, paths: Iterable[str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for path in paths:
            if not path.endswith(".py") or path not in self.tree:
                continue
            if path not in self.named:
                self.named[path] = self._named(path)
            found.update(self.named[path])
        return found

    def _named(self, path: str) -> dict[str, str]:
        parent = PurePosixPath(path).parent
        found: dict[str, str] = {}
        for value in _strings(self.tree[path]):
            for name in (value, f"{parent}/{value}"):
                if name in self.blobs:
                    found[name] = self.blobs[name]
                elif name and name != "." and name in self.folders:
                    if name not in self.cache:
                        members = {file: blob for file, blob in self.blobs.items() if file.startswith(name + "/")}
                        self.cache[name] = hashlib.sha256(json.dumps(members, sort_keys=True).encode()).hexdigest()
                    found[name + "/"] = self.cache[name]
        return found


def cached_cases(units: Sequence[Unit], verdicts: Callable[[str, str], object | None]) -> set[str]:
    return {
        test
        for unit in units
        if verdicts(unit.kind, unit.key) is not None
        for test in (json.loads(unit.manifest).get("tests") if unit.manifest else None) or unit.members
    }


def cases_of(objects: Objects, unit: Unit) -> Sequence[str]:
    """Return the recorded cases a unit's stored manifest holds, or its members when it holds none."""
    path = unit_path(unit.kind, unit.key, "manifest")
    return list(json.loads(objects.read(path))["tests"] if objects.exists(path) else ()) or unit.members


def partition_of(test: str, count: int) -> int:
    return int.from_bytes(hashlib.sha256(test.encode(errors="surrogateescape")).digest()[:8], "big") % count
