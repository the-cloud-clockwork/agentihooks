import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from scripts.ci_mutation.scope import is_test_file

CONTEXT = "context.sha"
SHARED = ".shared"
# A restored cache of about 1 GB compressed held 3 GB of records and outran the planner's five minute job.
CACHE_BYTES = 512 * 1024 * 1024
READ_KINDS = frozenset({"importlib", "read.outside"})


def records_within(folder: Path) -> tuple[list[Path], list[Path]]:
    sized = sorted(((path.stat(), path) for path in folder.glob("*.json")), key=lambda item: -item[0].st_mtime)
    kept, dropped, total = [], [], 0
    for stat, path in sized:
        total += stat.st_size
        (kept if total <= CACHE_BYTES else dropped).append(path)
    return kept, dropped


def cap(folder: Path) -> int:
    dropped = records_within(folder)[1]
    for path in dropped:
        path.unlink()
    return len(dropped)


def source_path(filename: str, work: Path, root: Path, tracked: set[str] | None = None) -> str | None:
    path = Path(filename).resolve()
    for prefix in (work, root):
        if path.is_relative_to(prefix):
            relative = path.relative_to(prefix).as_posix()
            if (tracked is None or relative in tracked) and (root / relative).is_file():
                return relative
    return None


def measured_dependencies(
    coverage_file: Path, work: Path, root: Path, nodeids: list[str], tracked: set[str] | None = None
) -> dict[str, list[str]]:
    from coverage import CoverageData

    data = CoverageData(basename=str(coverage_file))
    data.read()
    if not data.measured_files():
        return {}
    prefixes = {prefix: prefix.resolve() for prefix in dict.fromkeys((work, root))}
    resolved: dict[str, str | None] = {}

    def path_for(filename: str) -> str | None:
        if filename not in resolved:
            resolved[filename] = source_path(filename, prefixes[work], prefixes[root], tracked)
        return resolved[filename]

    shared: set[str] = set()
    found: dict[str, set[str]] = {}
    for module in list(sys.modules.values()):
        filename = getattr(module, "__file__", None)
        if isinstance(filename, str) and (path := path_for(filename)):
            shared.add(path)
    if data.has_arcs():
        query = (
            "SELECT DISTINCT f.path, c.context, X'01' FROM arc a "
            "JOIN file f ON f.id = a.file_id JOIN context c ON c.id = a.context_id "
            "WHERE a.fromno > 0 OR a.tono > 0"
        )
    else:
        query = (
            "SELECT f.path, c.context, b.numbits FROM line_bits b "
            "JOIN file f ON f.id = b.file_id JOIN context c ON c.id = b.context_id"
        )
    with closing(sqlite3.connect(Path(data.data_filename()).as_uri() + "?mode=ro", uri=True)) as connection:
        for filename, context, numbits in connection.execute(query):
            if not any(numbits) or not (path := path_for(filename)):
                continue
            if context:
                found.setdefault(context.rpartition("|")[0], set()).add(path)
            else:
                shared.add(path)
    if not any(node in found for node in nodeids):
        return {}
    test_modules = {path for path in shared if path.startswith("tests/") and is_test_file(path)}
    return {node: sorted(found.get(node, set()) | (shared - test_modules)) for node in nodeids}


def resource_reads(result: dict[str, Any]) -> list[str] | None:
    nodes = result.get("durations", {})
    reads = result.get("reads")
    if not nodes or not isinstance(reads, dict):
        return None
    found = set[str]()
    for node in nodes:
        paths = cast(dict[str, Any], reads).get(node)
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in cast(list[Any], paths)):
            return None
        found.update(cast(list[str], paths))
    return sorted(found)


def read_failures(reasons: object, complete: bool, valid: bool) -> set[tuple[str, str]]:
    failures = set[tuple[str, str]]()
    if not valid:
        failures.add(("invalid-files", ""))
    if not complete:
        for reason in cast(list[Any], reasons) if isinstance(reasons, list) else []:
            if (
                isinstance(reason, list)
                and len(cast(list[Any], reason)) == 3
                and isinstance(reason[0], str)
                and isinstance(reason[1], str)
            ):
                if reason[0] not in READ_KINDS:
                    failures.add((reason[0], reason[1]))
            else:
                failures.add(("invalid-reasons", ""))
        if not failures:
            failures.add(("unknown-escape", ""))
    return failures


def measured_resource_reads(
    folder: Path, nodeids: list[str], tracked: set[str]
) -> tuple[dict[str, list[str] | None], dict[str, list[str]]]:
    found = dict[str, set[str] | None]()
    observed = dict[str, set[str]]()
    incomplete = dict[tuple[str, str], set[str]]()
    nodes = set(nodeids)
    for path in folder.glob("*.jsonl"):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            node = row["test"]
            if node not in nodes:
                continue
            reasons = row.get("reasons")
            followed = (
                isinstance(reasons, list)
                and bool(cast(list[Any], reasons))
                and all(
                    isinstance(reason, list)
                    and len(cast(list[Any], reason)) == 3
                    and cast(list[Any], reason)[0] in READ_KINDS
                    for reason in cast(list[Any], reasons)
                )
            )
            complete = row.get("escapes") is False or row.get("escapes") is True and followed
            files = row.get("files")
            valid = isinstance(files, list) and all(isinstance(name, str) for name in cast(list[Any], files))
            named = cast(list[str], files) if valid else []
            paths = {name for name in named if name in tracked}
            observed.setdefault(node, set[str]()).update(paths)
            for failure in read_failures(cast(object, reasons), complete, valid):
                incomplete.setdefault(failure, set[str]()).add(node)
            if not complete or not valid:
                found[node] = None
            elif (known := found.setdefault(node, set[str]())) is not None:
                known.update(paths, (name for name in named if name.endswith("/")))
    if missing := nodes - found.keys():
        incomplete[("missing-row", "")] = missing
    print(
        "Mutation read evidence: "
        + json.dumps(
            {
                "complete": sum(paths is not None for paths in found.values()),
                "total": len(nodes),
                "reasons": [
                    {"event": event, "source": source, "nodes": len(affected)}
                    for (event, source), affected in sorted(incomplete.items())
                ],
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return (
        {node: sorted(paths) if paths is not None else None for node, paths in found.items()},
        {node: sorted(paths) for node, paths in observed.items()},
    )


def digest(value: dict | list) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass
class StoredStats:
    root: Path
    folder: Path
    context: dict
    changes: dict
    misses: Counter = field(default_factory=Counter)
    changed: Counter = field(default_factory=Counter)
    shared: set = field(default_factory=set)

    def pointer(self, path: str) -> Path:
        context = {name: value for name, value in self.context.items() if name != "inventory"}
        return self.folder / f"{digest({'context': context, 'path': path})}.index"

    def context_digest(self) -> str:
        return digest({name: value for name, value in self.context.items() if name != "inventory"})

    def scope(self, inputs: dict) -> dict:
        return {source: lines for source, lines in self.changes.items() if source in inputs}

    def identity(
        self,
        path: str,
        inputs: dict[str, str],
        scope: dict,
        measured: bool,
        discovery: str = "",
        reads: list[str] | None = None,
    ) -> str:
        context = {name: value for name, value in self.context.items() if name != "inventory"}
        return digest(
            {
                "context": context,
                "path": path,
                "inputs": inputs,
                "scope": scope,
                "measured": measured,
                "discovery": discovery,
                "reads": reads,
            }
        )

    @staticmethod
    def read(record_file: Path) -> dict | None:
        try:
            return json.loads(record_file.read_text())
        except ValueError:
            record_file.unlink()
            return None

    def share(self, value: dict | list) -> str:
        key = digest(value)
        if key not in self.shared:
            (self.folder / f"{key}{SHARED}").write_text(json.dumps(value, sort_keys=True))
            self.shared.add(key)
        return key

    def unshare(self, key: object) -> dict | list | None:
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
            return None
        shared_file = self.folder / f"{key}{SHARED}"
        return self.read(shared_file) if shared_file.is_file() else None

    def prune(self) -> None:
        cap(self.folder)
        for record_file in self.folder.glob("*.json"):
            self.read(record_file)

    def current_digest(self, name: str, digests: dict[str, str | None]) -> str | None:
        if name not in digests:
            file = self.root / name
            digests[name] = hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None
        return digests[name]

    def load(
        self,
        path: str,
        check: Callable[[dict[str, str], bool, str, list[str] | None], bool] | None = None,
        digests: dict[str, str | None] | None = None,
    ) -> dict | None:
        pointer = self.pointer(path)
        if not pointer.is_file():
            self.misses["no pointer"] += 1
            return None
        key = pointer.read_text()
        if not re.fullmatch(r"[0-9a-f]{64}", key) or not (record_file := self.folder / f"{key}.json").is_file():
            self.misses["no record"] += 1
            return None
        if (record := self.read(record_file)) is None:
            self.misses["no record"] += 1
            return None
        record = cast(dict[str, Any], record)
        inputs = cast(dict[str, str] | None, self.unshare(record["inputs"]))
        scope, measured = record["scope"], record["measured"]
        if inputs is None:
            self.misses["no inputs"] += 1
            return None
        discovery = record.get("discovery", "")
        reads = resource_reads(record)
        if (
            record["key"] != key
            or record["status"] != 0
            or key != self.identity(path, inputs, scope, measured, discovery, reads)
        ):
            self.misses["identity"] += 1
            return None
        if not inputs.keys() <= set(self.context["inventory"]) or self.scope(inputs) not in ({}, scope):
            self.misses["scope"] += 1
            return None
        digests = {} if digests is None else digests
        changed = [
            name
            for name, fingerprint in inputs.items()
            if (current := self.current_digest(name, digests)) is None or current != fingerprint
        ]
        if changed:
            self.misses["inputs"] += 1
            self.changed.update(changed)
            return None
        if check is not None and not check(inputs, measured, discovery, reads):
            self.misses["check"] += 1
            return None
        result = {
            name: value
            for name, value in record.items()
            if name not in {"key", "inputs", "scope", "measured", "discovery", "context"}
        }
        if "dependencies" in result:
            result["dependencies"] = {test: self.unshare(ref) for test, ref in result["dependencies"].items()}
            if None in result["dependencies"].values():
                self.misses["no inputs"] += 1
                return None
        return {**result, "reused": True} if measured else result

    def save(
        self, path: str, result: dict[str, Any], inputs: dict[str, str], measured: bool, discovery: str = ""
    ) -> None:
        scope = self.scope(inputs)
        key = self.identity(path, inputs, scope, measured, discovery, resource_reads(result))
        if "dependencies" in result:
            result = {
                **result,
                "dependencies": {test: self.share(paths) for test, paths in result["dependencies"].items()},
            }
        record = {
            **result,
            "key": key,
            "inputs": self.share(inputs),
            "scope": scope,
            "measured": measured,
            "discovery": discovery,
            "context": self.context_digest(),
        }
        (self.folder / f"{key}.json").write_text(json.dumps(record))
        self.pointer(path).write_text(key)
        (self.folder / CONTEXT).write_text(record["context"])
