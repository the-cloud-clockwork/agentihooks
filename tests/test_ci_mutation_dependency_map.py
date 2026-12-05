import json
import sqlite3
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from coverage import CoverageData

from scripts.ci_mutation import stats_dependencies


def reference_path(filename: str, work: Path, root: Path, tracked: set[str] | None) -> str | None:
    path = Path(filename).resolve()
    for prefix in (work.resolve(), root.resolve()):
        if path.is_relative_to(prefix):
            relative = path.relative_to(prefix).as_posix()
            if (tracked is None or relative in tracked) and (root / relative).is_file():
                return relative
    return None


def reference_dependencies(
    coverage_file: Path, work: Path, root: Path, nodeids: list[str], tracked: set[str] | None = None
) -> dict[str, list[str]]:
    data = CoverageData(basename=str(coverage_file))
    data.read()
    shared: set[str] = set()
    found: dict[str, set[str]] = {}
    for module in list(stats_dependencies.sys.modules.values()):
        filename = getattr(module, "__file__", None)
        if isinstance(filename, str) and (path := reference_path(filename, work, root, tracked)):
            shared.add(path)
    for filename in sorted(data.measured_files()):
        if not (path := reference_path(filename, work, root, tracked)):
            continue
        contexts = {context for values in data.contexts_by_lineno(filename).values() for context in values}
        if "" in contexts:
            shared.add(path)
        for context in filter(None, contexts):
            found.setdefault(context.rpartition("|")[0], set()).add(path)
    if not any(node in found for node in nodeids):
        return {}
    test_modules = {path for path in shared if path.startswith("tests/") and stats_dependencies.is_test_file(path)}
    return {node: sorted(found.get(node, set()) | (shared - test_modules)) for node in nodeids}


def sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: bool
) -> tuple[Path, Path, Path, list[str], set[str]]:
    root, work = tmp_path / "source", tmp_path / "mutants"
    paths = {"shared.py", "loaded.py", "run.py", "other.py", "zero.py", "negative.py", "tests/test_skipped.py"}
    for relative in paths | {"untracked.py"}:
        for prefix in (root, work):
            path = prefix / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("value = 1\n")
    coverage_file = tmp_path / ".coverage"
    data = CoverageData(basename=str(coverage_file))
    first, second, skipped = "tests/test_a.py::test_a[one|two]", "tests/test_b.py::test_b", "skipped"
    contexts = {
        "": ["shared.py", "tests/test_skipped.py"],
        first + "|setup": ["run.py"],
        first + "|run": ["run.py", "loaded.py", "untracked.py", "missing.py"],
        first + "|teardown": ["run.py"],
        second + "|run": ["other.py"],
    }
    for context, relatives in contexts.items():
        data.set_context(context)
        files = [str(work / path) for path in relatives] + [str(tmp_path / "external.py")]
        if branch:
            data.add_arcs({filename: {(-1, 1), (1, 2), (2, -1)} for filename in files})
        else:
            data.add_lines({filename: {0, 1, 2, 20} for filename in files})
    for context in ("", first + "|run"):
        data.set_context(context)
        if branch:
            data.add_arcs({str(work / "negative.py"): {(-2, -1), (0, 0)}})
        else:
            data.add_lines({str(work / "zero.py"): {1}})
    data.write()
    if not branch:
        with sqlite3.connect(coverage_file) as connection:
            connection.execute(
                "UPDATE line_bits SET numbits = ? WHERE file_id IN (SELECT id FROM file WHERE path = ?)",
                (b"\x00\x00", str(work / "zero.py")),
            )
    loaded = SimpleNamespace(__file__=str(work / "loaded.py"))
    monkeypatch.setattr(stats_dependencies, "sys", SimpleNamespace(modules={"first": loaded, "alias": loaded}))
    return coverage_file, work, root, [second, first, skipped], paths


@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.parametrize("tracked_only", [False, True])
@pytest.mark.feature("mutation-stats-dependency-map-one-query")
def test_dependency_map_matches_the_previous_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: bool, tracked_only: bool
) -> None:
    coverage_file, work, root, nodes, tracked = sample(tmp_path, monkeypatch, branch)
    selected = tracked if tracked_only else None
    expected = reference_dependencies(coverage_file, work, root, nodes, selected)
    actual = stats_dependencies.measured_dependencies(coverage_file, work, root, nodes, selected)
    assert json.dumps(actual) == json.dumps(expected)
    assert list(actual) == nodes
    assert "zero.py" not in actual[nodes[1]]
    assert "negative.py" not in actual[nodes[1]]
    assert actual["skipped"] == ["loaded.py", "shared.py"]
    assert stats_dependencies.measured_dependencies(coverage_file, work, root, ["absent"], selected) == {}


@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.feature("mutation-stats-dependency-map-one-query")
def test_dependency_map_reads_all_file_contexts_in_one_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: bool
) -> None:
    coverage_file, work, root, nodes, tracked = sample(tmp_path, monkeypatch, branch)
    queries: list[str] = []
    connect = sqlite3.connect

    def traced_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(queries.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced_connect)
    stats_dependencies.measured_dependencies(coverage_file, work, root, nodes, tracked)
    relations = [
        query
        for query in queries
        if "select" in query.lower()
        and "context" in query.lower()
        and ("line_bits" in query.lower() or "arc" in query.lower())
    ]
    assert len(relations) == 1, relations


@pytest.mark.feature("mutation-stats-dependency-map-one-query")
def test_dependency_map_opens_coverage_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coverage_file, work, root, nodes, tracked = sample(tmp_path, monkeypatch, False)
    refused: list[str] = []
    connect = sqlite3.connect

    def probed_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        if str(args[0]).startswith("file:"):
            try:
                connection.execute("CREATE TABLE probe (x)")
            except sqlite3.OperationalError as error:
                refused.append(str(error))
        return connection

    monkeypatch.setattr(sqlite3, "connect", probed_connect)
    stats_dependencies.measured_dependencies(coverage_file, work, root, nodes, tracked)
    assert refused == ["attempt to write a readonly database"]


@pytest.mark.parametrize("same_root", [False, True])
@pytest.mark.feature("mutation-stats-dependency-map-one-query")
def test_dependency_map_resolves_each_path_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_root: bool
) -> None:
    coverage_file, work, root, nodes, tracked = sample(tmp_path, monkeypatch, False)
    if same_root:
        root = work
    calls: Counter[Path] = Counter()
    resolve = Path.resolve

    def counted_resolve(path: Path, strict: bool = False) -> Path:
        calls[path] += 1
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", counted_resolve)
    stats_dependencies.measured_dependencies(coverage_file, work, root, nodes, tracked)
    assert calls[work / "loaded.py"] == 1
    assert calls[work] == 1
    assert calls[root] == 1
    assert all(count == 1 for count in calls.values()), calls


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.feature("mutation-stats-dependency-map-one-query")
def test_dependency_map_keeps_empty_coverage_empty(tmp_path: Path, existing: bool) -> None:
    coverage_file = tmp_path / ".coverage"
    if existing:
        data = CoverageData(basename=str(coverage_file))
        data.add_lines({})
        data.write()
    assert stats_dependencies.measured_dependencies(coverage_file, tmp_path, tmp_path, ["missing"]) == {}
