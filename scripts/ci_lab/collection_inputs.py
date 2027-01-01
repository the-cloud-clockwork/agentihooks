import ast
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import PurePosixPath

from scripts.ci_lab.objects import Objects, unit_path
from scripts.ci_lab.units import Unit


class NamedInputs:
    def __init__(self, tree: Mapping[str, bytes], blobs: Mapping[str, str]) -> None:
        self.tree = tree
        self.blobs = blobs
        self.folders = {str(parent) for path in blobs for parent in PurePosixPath(path).parents}
        self.cache: dict[str, str] = {}
        self.parsed: dict[str, set[str]] = {}

    def of(self, paths: Iterable[str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for path in paths:
            if not path.endswith(".py") or path not in self.tree:
                continue
            if path not in self.parsed:
                try:
                    source = ast.parse(self.tree[path])
                except SyntaxError:
                    self.parsed[path] = set()
                else:
                    self.parsed[path] = {
                        node.value
                        for node in ast.walk(source)
                        if isinstance(node, ast.Constant) and isinstance(node.value, str)
                    }
            for value in self.parsed[path]:
                value = value.replace("\\", "/").removeprefix("./").rstrip("/")
                for name in (value, f"{PurePosixPath(path).parent}/{value}"):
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
