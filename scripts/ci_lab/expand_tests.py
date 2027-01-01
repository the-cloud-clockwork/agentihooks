"""Test units from the dependency manifest: a content fingerprint per test and file sized test batches.

A test's fingerprint covers the hashes of the units it executed, every repository file it opened, its own test
module and every test tree module that module imports, and a part every test shares: the dependency pins, the test
support modules, every Python file outside the measured trees, and the pytest invocation, which replaces the
manifest's invalidation by workflow files. A broad test, whose closure escaped the tracer or that opened files
outside the manifest, is keyed on every file under the measured trees and the test trees instead of its own units.
"""

import ast
import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from functools import lru_cache
from pathlib import PurePosixPath
from statistics import fmean
from typing import Any, NamedTuple

from scripts import dep_manifest
from scripts.ci_lab.collection_inputs import NamedInputs, partition_of
from scripts.ci_lab.digests import TestInputs, Toolchain, test_key
from scripts.ci_lab.pass_times import part, step
from scripts.ci_lab.sources import Sources, folder
from scripts.ci_lab.units import Unit

LEFT_OUT = ("docker", "network")
PYTEST_INVOCATION = (
    "pytest",
    "--dist",
    "loadgroup",
    "--timeout=60",
    "-p",
    "tests.pass_record",
    "-p",
    "tests.flake_ledger",
    "-m",
    " and ".join(f"not {name}" for name in LEFT_OUT),
)
MARKS = tuple(f"mark.{name}" for name in LEFT_OUT)
BROAD_TREES = (*dep_manifest.MEASURED, "tests/")
KIND = "test"
BATCH_SECONDS = 60.0
UNLISTED = "unlisted"


def _text_digest(text: str) -> str:
    """Return the sha256 of a record's text."""
    return hashlib.sha256(text.encode()).hexdigest()


def _digest(record: object) -> str:
    """Return the sha256 of a record's canonical JSON."""
    return _text_digest(json.dumps(record, sort_keys=True, separators=(",", ":")))


def _member(name: str, value: str | None) -> str:
    """Return one member of a record as its canonical JSON writes it, for a record joined from texts made once."""
    return f"{json.dumps(name)}:{json.dumps(value)}"


def _blob(tree: Mapping[str, bytes], path: str) -> str | None:
    """Return the sha256 of a tree file, or None when the tree lacks it."""
    content = tree.get(path)
    return hashlib.sha256(content).hexdigest() if content is not None else None


def _listings(tree: Mapping[str, bytes]) -> dict[str, str | None]:
    """Return the hash of the names each folder of the tree holds, for a record that names the folder it listed."""
    held: dict[str, set[str]] = {"./": set()}
    for path in tree:
        parent, _, name = path.rpartition("/")
        while parent:
            folder = f"{parent}/"
            known = folder in held
            held.setdefault(folder, set()).add(name)
            if known:
                break
            parent, _, name = parent.rpartition("/")
        else:
            held["./"].add(name)
    return {folder: _digest(sorted(names)) for folder, names in held.items()}


def _cached_blob(tree: Mapping[str, bytes], path: str, cache: dict[str, str | None]) -> str | None:
    """Return _blob(tree, path), hashing a given path at most once per cache. The cache holds the `_listings` of the
    tree, so a folder it lacks holds nothing."""
    if path not in cache:
        cache[path] = _digest([]) if path.endswith("/") else _blob(tree, path)
    return cache[path]


def is_test_module(path: str) -> bool:
    """Return whether a path is a pytest test module under the test tree."""
    return path.startswith("tests/") and path.endswith(".py") and PurePosixPath(path).name.startswith("test_")


def module_of(test: str) -> str:
    """Return the path of the test module a manifest test or a whole module member names."""
    return dep_manifest.node(test).partition("::")[0]


def _shared(path: str) -> bool:
    """Return whether a Python file outside the measured trees and the test modules keys every test."""
    return path.endswith(".py") and not path.startswith(dep_manifest.MEASURED) and not is_test_module(path)


def _reached(tree: Mapping[str, bytes], path: str, reached: set[str], sources: Sources) -> set[str]:
    """Return the test tree modules a test module reaches through its imports, added to the modules already reached.

    The manifest records no test module another test module imports, since an import's own read is not a test read.
    """
    if path in reached or path not in tree:
        return reached
    reached.add(path)
    try:
        names = sources.imports(tree[path], PurePosixPath(path).parent.parts)
    except SyntaxError:
        return reached
    for name in names:
        module = f"{name.replace('.', '/')}.py"
        if module.startswith("tests/"):
            _reached(tree, module, reached, sources)
    return reached


def _unit_keys(units: Sequence[str], tree: Mapping[str, bytes], sources: Sources) -> list[str | None]:
    """Return the hash of every manifest unit in the tree, None for a unit the tree no longer holds."""
    pairs = [name.split("::") for name in units]
    found = {path: sources.functions(tree[path]) for path in {pair[0] for pair in pairs} if path in tree}
    hashes = {path: functions for path, (functions, _) in found.items()}
    ambient = {
        path: {name: functions[name] for name in names if name in functions}
        for path, (functions, names) in found.items()
    }
    keys: list[str | None] = []
    for path, unit in pairs:
        if unit not in hashes.get(path, {}):
            keys.append(None)
            continue
        parents = dep_manifest.unit_dependencies(unit) - {unit}
        scoped = {**ambient[path], **{name: hashes[path][name] for name in parents if name in hashes[path]}}
        keys.append(_digest({"unit": hashes[path][unit], "ambient": scoped}))
    return keys


def _loaded_key(loading: Sequence[str], tree: Mapping[str, bytes], sources: Sources) -> str:
    """Return the hash of what the measured trees run while their modules load: their module level code, class bodies
    and the functions the manifest saw run then. A test can read its result without running a line of it."""
    keys: dict[str, str] = {}
    functions = set(loading)
    for path, content in tree.items():
        if path.startswith(dep_manifest.MEASURED) and path.endswith(".py"):
            hashes, ambient = sources.functions(content)
            for name, value in hashes.items():
                if name in ambient or f"{path}::{name}" in functions:
                    keys[f"{path}::{name}"] = value
    return _digest(keys)


def broad(record: Mapping[str, Any]) -> bool:
    """Return whether a manifest record's dependencies are unknown, so it is keyed on the measured tree.

    A record without the tracer's escapes flag is broad; a record listing files it opened outside the manifest is too.
    """
    return record.get("escapes", True) or bool(record.get("outside"))


def fingerprints(
    manifest: Mapping[str, Any], tree: Mapping[str, bytes], invocation: Sequence[str] = PYTEST_INVOCATION
) -> dict[str, str]:
    """Return a content key per manifest test over the repository tree it runs against.

    The tree maps every tracked path to its blob content, hashed at most once per call. The invocation is the
    interpreter and pytest arguments the executor runs, without its slot count. Inputs the manifest does not record,
    such as the clock, the network and environment variables, are not keyed. What is read from a source file is kept
    where `sources.kept_in` around the call says.
    """
    sources = Sources(folder())
    cache = _listings(tree)
    shared = _digest(
        {
            "invocation": list(invocation),
            "files": {
                path: _cached_blob(tree, path, cache) for path in dep_manifest.GLOBAL_FILES.union(filter(_shared, tree))
            },
        }
    )
    measured = _digest({path: _cached_blob(tree, path, cache) for path in tree if path.startswith(BROAD_TREES)})
    names: list[str] = manifest["units"]
    with part("source hashes"):
        units = _unit_keys(names, tree, sources)
    with part("loaded code"):
        loaded = _loaded_key(manifest["loading"], tree, sources) if "loading" in manifest else None
    with part("test imports"):
        owns = {dep_manifest.node(test).partition("::")[0] for test in manifest["tests"]}
        reached = {own: _reached(tree, own, set(), sources) for own in owns}
        sources.save()
    keys: dict[str, str] = {}
    with part("test digests"):
        places = {name: place for place, name in enumerate(sorted(set(names)))}
        ranks = [places[name] for name in names]
        unit_texts = dict(zip(ranks, map(_member, names, units), strict=True))
        file_texts: dict[str, str] = {}
        opened: dict[tuple[str, ...], str] = {}
        for test, record in manifest["tests"].items():
            own = dep_manifest.node(test).partition("::")[0]
            named = (own, *record["files"])
            if named not in opened:
                paths = sorted({*named, *reached[own]})
                for path in paths:
                    if path not in file_texts:
                        file_texts[path] = _member(path, _cached_blob(tree, path, cache))
                opened[named] = ",".join([file_texts[path] for path in paths])
            found = [f'"files":{{{opened[named]}}}', _member("shared", shared), _member("test", test)]
            if broad(record):
                found.append(_member("tree", measured))
            else:
                executed: list[int] = record["units"]
                ran = ",".join([unit_texts[rank] for rank in sorted({ranks[index] for index in executed})])
                found.append(f'"units":{{{ran}}}')
                if loaded is not None:
                    found.insert(1, _member("loaded", loaded))
            keys[test] = _text_digest(f"{{{','.join(found)}}}")
    return keys


class Marks(NamedTuple):
    """The tests of a module that carry a LEFT_OUT marker, as `test` or `Class::test`, and whether others do not."""

    left_out: frozenset[str]
    others: bool


@lru_cache(maxsize=1024)
def _marks(content: bytes) -> Marks:
    """Return the marks of a test module's source, a test anywhere outside a function body included."""
    left_out: set[str] = set()
    others: set[str] = set()

    def visit(parent: ast.AST, prefix: str) -> None:
        for node in ast.iter_child_nodes(parent):
            if isinstance(node, ast.ClassDef):
                visit(node, f"{prefix}{node.name}::")
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node, prefix)
            elif node.name.startswith("test"):
                found = (mark.func if isinstance(mark, ast.Call) else mark for mark in node.decorator_list)
                marked = any(ast.unparse(mark).endswith(MARKS) for mark in found)
                (left_out if marked else others).add(prefix + node.name)

    visit(ast.parse(content), "")
    return Marks(frozenset(left_out), bool(others))


def _module_marks(tree: Mapping[str, bytes], path: str) -> Marks:
    """Return the marks of a tree's test module. A module that is missing, or does not parse, has no marked test."""
    content = tree.get(path, b"")
    if any(mark.encode() in content for mark in MARKS):
        with suppress(SyntaxError):
            return _marks(content)
    return Marks(frozenset(), True)


def without_left_out_tests(manifest: Mapping[str, Any], tree: Mapping[str, bytes]) -> dict[str, Any]:
    """Return the manifest without the tests that carry a LEFT_OUT marker in the tree: a unit finds no Docker daemon and
    no network."""
    marked = {
        path: _module_marks(tree, path).left_out for path in {test.partition("::")[0] for test in manifest["tests"]}
    }
    kept: dict[str, Any] = {}
    for test, record in manifest["tests"].items():
        path, _, name = dep_manifest.node(test).partition("::")
        if name.partition("[")[0] not in marked[path]:
            kept[test] = record
    return {**manifest, "tests": kept}


def unlisted_modules(manifest: Mapping[str, Any], tree: Mapping[str, bytes]) -> list[str]:
    """List the test modules of the tree that hold no manifest test."""
    listed = {test.partition("::")[0] for test in manifest["tests"]}
    return sorted(path for path in tree if is_test_module(path) and path not in listed)


def unlisted_test_hashes(manifest: Mapping[str, Any], tree: Mapping[str, bytes]) -> dict[str, str]:
    """Return the sha256 of every test module of the tree that holds no manifest test, of each conftest pytest loads
    for such a module and of each test tree module either imports, and while there is such a module, of every file
    under the measured and test trees, since the manifest records no file a test it never ran reads."""
    reached: set[str] = set()
    sources = Sources()
    for path in unlisted_modules(manifest, tree):
        for parent in PurePosixPath(path).parents:
            _reached(tree, (parent / "conftest.py").as_posix(), reached, sources)
        _reached(tree, path, reached, sources)
    if reached:
        reached.update(path for path in tree if path.startswith(BROAD_TREES))
    return {path: hashlib.sha256(tree[path]).hexdigest() for path in reached}


def _whole_units(
    manifest: Mapping[str, Any], tree: Mapping[str, bytes], paths: Iterable[str], toolchain: Toolchain
) -> tuple[Unit, ...]:
    """Return one test unit per test module among the paths that holds a test without a LEFT_OUT marker, its member the
    module's path, keyed as a broad test over the tree, the files the manifest's `UNLISTED` notes say the module opened
    outside it and the files its manifest tests opened, with the pytest invocation and the toolchain.
    """
    noted: Mapping[str, Sequence[str]] = manifest.get(UNLISTED, {})
    opened = {path: {*noted.get(path, ())} for path in paths if _module_marks(tree, path).others}
    for test, record in manifest["tests"].items():
        path = module_of(test)
        if path in opened:
            opened[path].update(record["files"], record.get("outside", ()))
    keys = fingerprints({"units": [], "tests": {path: {"files": sorted(opened[path])} for path in opened}}, tree)
    payload = json.dumps({"tests": {}})
    return tuple(
        Unit(
            KIND,
            test_key(TestInputs({path: keys[path]}, {}, PYTEST_INVOCATION, toolchain)),
            (path,),
            payload,
            hashlib.sha256(payload.encode()).hexdigest(),
        )
        for path in sorted(opened)
    )


def unlisted_units(
    manifest: Mapping[str, Any], tree: Mapping[str, bytes], paths: Iterable[str], toolchain: Toolchain
) -> tuple[Unit, ...]:
    """Return one whole module unit per test module among the paths that the tree holds and that holds no manifest
    test. A module whose every test carries a LEFT_OUT marker makes none."""
    modules = set(paths).intersection(unlisted_modules(manifest, tree))
    return _whole_units(manifest, tree, modules, toolchain)


def missing_units(
    manifest: Mapping[str, Any], tree: Mapping[str, bytes], suite: Sequence[Unit], toolchain: Toolchain
) -> tuple[Unit, ...]:
    """Return one whole module unit per test module of the tree that neither the manifest nor a unit of the suite
    names, none when there is no such module."""
    held = {module_of(member) for unit in suite for member in unit.members}
    missing = set(unlisted_modules(manifest, tree)) - held
    return _whole_units(manifest, tree, missing, toolchain) if missing else ()


def unlisted_line(count: int, commit: str) -> str:
    """Return the line a check's summary adds for the test files the manifest of the commit does not name."""
    if not count:
        return ""
    files, runs = ("test file is", "it runs") if count == 1 else ("test files are", "each runs")
    return f"\n{count} {files} in the tree and not in the test list of {commit}, so {runs} in a unit of its own."


def _parts(tests: list[str], seconds: Mapping[str, float], target: float) -> list[tuple[str, ...]]:
    """Return the fewest longest first balanced parts of one file's tests that each fit the target."""
    ordered = sorted(tests, key=lambda test: -seconds[test])
    for count in range(2, len(tests)):
        parts = [[test] for test in ordered[:count]]
        loads = [seconds[test] for test in ordered[:count]]
        for test in ordered[count:]:
            lightest = loads.index(min(loads))
            parts[lightest].append(test)
            loads[lightest] += seconds[test]
        if max(loads) <= target:
            return [tuple(part) for part in parts]
    return [(test,) for test in ordered]


def batches(manifest: Mapping[str, Any], durations: Mapping[str, float], target: float) -> list[tuple[str, ...]]:
    """Return the manifest tests cut into batches of one test file each, split to fit the target seconds.

    A test without a recorded duration counts zero seconds; a file whose tests carry an xdist group stays whole.
    """
    files: dict[str, list[str]] = {}
    for test in sorted(manifest["tests"]):
        files.setdefault(dep_manifest.node(test).partition("::")[0], []).append(test)
    found: list[tuple[str, ...]] = []
    for tests in files.values():
        seconds = {test: durations.get(dep_manifest.node(test), 0.0) for test in tests}
        if any(dep_manifest.node(test) != test for test in tests) or sum(seconds.values()) <= target:
            found.append(tuple(tests))
        else:
            found.extend(_parts(tests, seconds, target))
    return found


def joined(cut: Sequence[tuple[str, ...]], durations: Mapping[str, float], target: float) -> list[tuple[str, ...]]:
    """Return the batches with whole files joined in order while their seconds fit the target, each at the place of its
    first file. The parts of a split file and a file over the target stay alone, and the files around them still join.

    A test without a recorded duration counts the mean of the recorded ones; without any, nothing is joined.
    """
    if not durations:
        return list(cut)
    unknown = fmean(durations.values())
    parts = Counter(module_of(batch[0]) for batch in cut)
    found: list[tuple[str, ...]] = []
    place, load = -1, target
    for batch in cut:
        seconds = sum(durations.get(dep_manifest.node(test), unknown) for test in batch)
        if parts[module_of(batch[0])] > 1 or seconds > target:
            found.append(batch)
        elif place >= 0 and load + seconds <= target:
            found[place] += batch
            load += seconds
        else:
            place, load = len(found), seconds
            found.append(batch)
    return found


@step("test_units")
def units(
    manifest: Mapping[str, Any],
    tree: Mapping[str, bytes],
    blobs: Mapping[str, str],
    durations: Mapping[str, float],
    toolchain: Toolchain,
    former: Mapping[str, str] | None = None,
    *,
    join: bool = False,
) -> tuple[Unit, ...]:
    """Return recorded batches, collecting parameterized files through current-case partitions of the same count."""
    listed = {module_of(test) for test in manifest["tests"]}.intersection(tree)
    changed: set[str] = (
        {path for path in listed if blobs.get(path) != former.get(path)} if former is not None else set()
    )
    manifest = without_left_out_tests(manifest, tree)
    parameterized = {module_of(test) for test in manifest["tests"] if "[" in dep_manifest.node(test)} & listed
    whole = _whole_units(manifest, tree, changed - parameterized, toolchain) if changed - parameterized else ()
    if former is not None:
        tests = {
            test: record
            for test, record in manifest["tests"].items()
            if module_of(test) in listed - (changed - parameterized)
        }
        manifest = {**manifest, "tests": tests}
    keys = fingerprints(manifest, tree)
    module_tests: dict[str, dict[str, Any]] = {}
    for test, record in manifest["tests"].items():
        if module_of(test) in parameterized:
            module_tests.setdefault(module_of(test), {})[test] = record
    module_keys = {path: _digest({test: keys[test] for test in tests}) for path, tests in module_tests.items()}
    named = NamedInputs(tree, blobs)
    found: list[Unit] = []
    with part("test batches"):
        cut = batches(manifest, durations, BATCH_SECONDS)
        counts = Counter(module_of(batch[0]) for batch in cut)
        seen: Counter[str] = Counter()
        for batch in joined(cut, durations, BATCH_SECONDS) if join else cut:
            modules = {module_of(test) for test in batch} & parameterized
            records = {test: manifest["tests"][test] for test in batch if module_of(test) not in parameterized}
            selectors: dict[str, str] = {}
            outside = {path for record in records.values() for path in record.get("outside", ())}
            for path in modules:
                count, index = counts[path], seen[path]
                seen[path] += 1
                selectors[path] = path if count == 1 else f"{path}@ci-lab-shard-{index}-{count}"
                records.update(
                    {
                        test: record
                        for test, record in module_tests[path].items()
                        if partition_of(dep_manifest.node(test), count) == index
                    }
                )
                outside.update(file for record in module_tests[path].values() for file in record.get("outside", ()))
            opened = {path: blobs[path] for path in outside if path in blobs}
            imports: Mapping[str, Sequence[str] | None] = manifest.get("imports", {})
            sources = modules | {file for path in modules for file in imports.get(path) or ()}
            opened.update(named.of(sources))
            keyed = {test: keys[test] for test in batch if module_of(test) not in parameterized}
            keyed.update({selectors[path]: module_keys[path] for path in modules})
            inputs = TestInputs(keyed, opened, PYTEST_INVOCATION, toolchain)
            payload = json.dumps({"tests": records})
            members = tuple(dict.fromkeys(selectors.get(module_of(test), test) for test in batch))
            found.append(Unit(KIND, test_key(inputs), members, payload, hashlib.sha256(payload.encode()).hexdigest()))
    return (*found, *whole)
