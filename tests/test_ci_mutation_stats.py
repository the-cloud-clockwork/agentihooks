import inspect
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.ci_mutation.stats import SharedStats, load_parts, read_shared, stats_key, write_part, write_shared

SELECTED = {"hooks/a.py": ({3, 1}, ["tests/test_b.py", "tests/test_a.py"]), "hooks/b.py": (set(), [])}
RECORDER = (("mutmut", "__main__.py"), "record_trampoline_hit")


def test_key_covers_the_head_and_every_selected_path_line_and_test():
    key = stats_key("abc", SELECTED)
    assert key == "6df05fe5947c94da6e3e1c5262188fc9769ba80a02104800600414894c163861"
    assert key == stats_key(
        "abc", {"hooks/b.py": (set(), []), "hooks/a.py": ({1, 3}, ["tests/test_a.py", "tests/test_b.py"])}
    )
    assert key != stats_key("abd", SELECTED)
    assert key != stats_key("abc", {**SELECTED, "hooks/a.py": ({1}, ["tests/test_a.py", "tests/test_b.py"])})
    assert key != stats_key("abc", {**SELECTED, "hooks/a.py": ({1, 3}, ["tests/test_a.py"])})
    assert key != stats_key("abc", {"hooks/a.py": SELECTED["hooks/a.py"]})


def test_group_folder_keeps_the_head_and_part():
    stats = SharedStats(Path("/stats"), "abc", (1, 2))
    assert stats.group(3) == SharedStats(Path("/stats/group-3"), "abc", (1, 2))
    assert SharedStats(Path("/stats"), "abc").part is None


def test_parts_round_trip_in_part_order(tmp_path):
    first, second = (
        [{"tests": {"f": ["t1"]}, "durations": {"t1": 1}, "cpu": 2}],
        [{"tests": {}, "durations": {}, "cpu": 0}],
    )
    write_part(tmp_path / "group-0/part-1.json", "k", (1, 2), second)
    write_part(tmp_path / "group-0/part-0.json", "k", (0, 2), first)
    assert json.loads((tmp_path / "group-0/part-1.json").read_text()) == {
        "key": "k",
        "part": 1,
        "parts": 2,
        "results": second,
        "split": "",
    }
    assert load_parts(tmp_path / "group-0", "k") == (first + second, "")


@pytest.mark.feature("mutation-stats-bounded-handoff")
def test_a_part_leaves_out_the_dependency_lists_and_keeps_the_callers_results(tmp_path: Path) -> None:
    kept = {"tests": {"f": ["t0"]}, "durations": {"t0": 2}, "cpu": 1.5, "status": 0, "reads": {"t0": ["a.json"]}}
    results = [{**kept, "dependencies": {"t0": ["scripts/a.py"]}}, {"cpu": 1}]
    write_part(tmp_path / "part-0.json", "k", (0, 1), results)
    assert json.loads((tmp_path / "part-0.json").read_text())["results"] == [kept, {"cpu": 1}]
    assert load_parts(tmp_path, "k") == ([kept, {"cpu": 1}], "")
    assert results[0]["dependencies"] == {"t0": ["scripts/a.py"]}


def test_an_empty_part_still_counts(tmp_path):
    write_part(tmp_path / "part-0.json", "k", (0, 1), [])
    assert load_parts(tmp_path, "k") == ([], "")


def test_missing_folder_or_parts_name_what_is_missing(tmp_path):
    assert load_parts(tmp_path / "absent", "k") == (
        [],
        f"mutation stats missing: no stats part in {tmp_path / 'absent'}",
    )
    (tmp_path / "empty").mkdir()
    assert load_parts(tmp_path / "empty", "k")[1].startswith("mutation stats missing: no stats part")
    write_part(tmp_path / "part-0.json", "k", (0, 3), [])
    write_part(tmp_path / "part-2.json", "k", (2, 3), [])
    assert load_parts(tmp_path, "k") == ([], "mutation stats missing: found parts [0, 2] of [3]")


def test_parts_that_disagree_on_their_count_are_missing(tmp_path):
    write_part(tmp_path / "part-0.json", "k", (0, 2), [])
    write_part(tmp_path / "part-1.json", "k", (1, 3), [])
    assert load_parts(tmp_path, "k") == ([], "mutation stats missing: found parts [0, 1] of [2, 3]")


def test_parts_that_split_the_tests_on_different_timings_are_refused(tmp_path):
    write_part(tmp_path / "part-0.json", "k", (0, 2), [{"tests": {}, "durations": {}, "cpu": 0}], "first")
    write_part(tmp_path / "part-1.json", "k", (1, 2), [], "second")
    assert load_parts(tmp_path, "k") == (
        [],
        "mutation stats split differs: the parts divided the tests on different timings",
    )
    write_part(tmp_path / "part-1.json", "k", (1, 2), [], "first")
    assert load_parts(tmp_path, "k") == ([{"tests": {}, "durations": {}, "cpu": 0}], "")


def test_a_part_collected_for_another_commit_or_selection_is_stale(tmp_path):
    write_part(tmp_path / "part-0.json", "k", (0, 3), [{"tests": {}, "durations": {}, "cpu": 0}])
    write_part(tmp_path / "part-1.json", "old", (1, 3), [])
    write_part(tmp_path / "part-2.json", "old", (2, 3), [])
    assert load_parts(tmp_path, "k") == (
        [],
        "mutation stats stale: parts [1, 2] were collected for another commit or selection",
    )


@pytest.mark.feature("mutation-stats-bounded-handoff")
def test_the_shared_stats_are_the_merged_list_bytes_in_part_file_order(tmp_path: Path) -> None:
    work = tmp_path / "work"
    folder = work / "parts"
    for index in range(11):
        result = {"tests": {"f": [f"t{index}é"]}, "durations": {f"t{index}": 0.1 * index}, "cpu": 1 / 3}
        write_part(folder / f"part-{index}.json", "k", (index, 11), [result] * (index % 3), "s")
    assert write_shared(folder, "k", work / "shared.json") == ""
    merged, reason = load_parts(folder, "k")
    assert (reason, len(merged)) == ("", 10)
    assert (work / "shared.json").read_bytes() == json.dumps(merged).encode()
    assert sorted(path.name for path in work.iterdir()) == ["parts", "shared.json"]


@pytest.mark.feature("mutation-stats-bounded-handoff")
@pytest.mark.parametrize("change", ["absent", "empty", "stale", "missing", "split"])
def test_the_shared_stats_refuse_what_load_parts_refuses_and_leave_no_file(tmp_path: Path, change: str) -> None:
    work = tmp_path / "work"
    folder = work / "parts"
    for index in range(3):
        write_part(folder / f"part-{index}.json", "k", (index, 3), [{"cpu": index}], "s")
    if change in ("absent", "empty"):
        for path in folder.iterdir():
            path.unlink()
        if change == "absent":
            folder.rmdir()
    elif change == "missing":
        (folder / "part-1.json").unlink()
    else:
        write_part(folder / "part-1.json", "other" if change == "stale" else "k", (1, 3), [], "other")
    reason = load_parts(folder, "k")[1]
    assert reason.startswith("mutation stats")
    assert write_shared(folder, "k", work / "shared.json") == reason
    assert sorted(path.name for path in work.iterdir()) == ([] if change == "absent" else ["parts"])


@pytest.mark.feature("mutation-stats-bounded-handoff")
@pytest.mark.parametrize("chunk", [1, 2, 3, 5, 8, 1 << 27])
@pytest.mark.parametrize(
    "text",
    [
        "[]",
        " \n[ \t]\r\n",
        '[{"a": 1}]',
        '[{"a": "]", "b": [1, {"c": ", "}]}, {}, {"d": 2.5e-3}]',
        '\n[\n  {"x": [ ]} ,\n\t{"y": null}\n]\n',
        '[{},{"a":1}]',
    ],
)
def test_reading_shared_stats_yields_what_json_loads_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int, text: str
) -> None:
    monkeypatch.setattr("scripts.ci_mutation.stats.SHARED_CHUNK", chunk)
    path = tmp_path / "shared.json"
    path.write_text(text)
    assert list(read_shared(path)) == json.loads(text)


@pytest.mark.feature("mutation-stats-bounded-handoff")
@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "Expecting value: line 1 column 1 (char 0)"),
        (" ", "Expecting value: line 1 column 1 (char 0)"),
        ("[", "Expecting value: line 1 column 1 (char 0)"),
        ("[{}", "Expecting value: line 1 column 1 (char 0)"),
        ('[{"a": }]', "Expecting value: line 1 column 7 (char 6)"),
        ("[{} {}]", "Expecting ',' delimiter: line 1 column 1 (char 0)"),
        ("[{},", "Expecting value: line 1 column 1 (char 0)"),
    ],
)
def test_reading_shared_stats_refuses_what_json_loads_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, error: str
) -> None:
    monkeypatch.setattr("scripts.ci_mutation.stats.SHARED_CHUNK", 2)
    path = tmp_path / "shared.json"
    path.write_text(text)
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)
    with pytest.raises(json.JSONDecodeError) as refused:
        list(read_shared(path))
    assert str(refused.value) == error


@pytest.mark.feature("mutation-stats-bounded-handoff")
def test_reading_shared_stats_refuses_a_file_that_is_not_a_list(tmp_path: Path) -> None:
    path = tmp_path / "shared.json"
    path.write_text("{}")
    with pytest.raises(json.JSONDecodeError) as refused:
        list(read_shared(path))
    assert str(refused.value) == "Expecting '[': line 1 column 1 (char 0)"


def _wide_part(index):
    paths = [f"hooks/module_{number:03}.py" for number in range(300)]
    tests = [f"tests/test_{index:02}.py::test_{number:02}" for number in range(40)]
    return {"reads": dict.fromkeys(tests, paths), "tests": {"f": tests}, "cpu": 0.5}


@pytest.mark.feature("mutation-stats-bounded-handoff")
def test_writing_shared_stats_holds_about_one_part(tmp_path):
    import tracemalloc

    folder = tmp_path / "parts"
    for index in range(20):
        write_part(folder / f"part-{index}.json", "k", (index, 20), [_wide_part(index)])
    total = sum(path.stat().st_size for path in folder.iterdir())
    tracemalloc.start()
    try:
        reason = write_shared(folder, "k", tmp_path / "shared.json")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert reason == ""
    assert peak < total / 2


@pytest.mark.feature("mutation-stats-bounded-handoff")
def test_reading_shared_stats_holds_about_one_result(tmp_path, monkeypatch):
    import tracemalloc

    monkeypatch.setattr("scripts.ci_mutation.stats.SHARED_CHUNK", 1 << 16)
    path = tmp_path / "shared.json"
    path.write_text(json.dumps([_wide_part(index) for index in range(20)]))
    total = path.stat().st_size
    tracemalloc.start()
    try:
        count = sum(1 for _ in read_shared(path))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert count == 20
    assert peak < total / 2


@pytest.mark.feature("mutation-stats-per-node-dependencies")
def test_measured_dependencies_include_collection_phases_and_preloaded_modules(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from coverage import CoverageData

    from scripts.ci_mutation.stats_dependencies import measured_dependencies

    root = tmp_path / "source"
    work = tmp_path / "mutants"
    paths = ["global.py", "setup.py", "run.py", "teardown.py", "loaded.py", "other.py"]
    for path in paths + ["untracked.py"]:
        for prefix in (root, work):
            (prefix / path).parent.mkdir(parents=True, exist_ok=True)
            (prefix / path).write_text("value = 1\n")
    coverage_file = tmp_path / "coverage"
    data = CoverageData(basename=str(coverage_file))
    data.set_context("")
    data.add_lines(
        {
            str(work / "global.py"): {1},
            str(work / "00_missing.py"): {1},
            str(work / "untracked.py"): {1},
            str(tmp_path / "00_external.py"): {1},
        }
    )
    first = "tests/test_a.py::test_a[one|two]"
    second = "tests/test_b.py::test_b"
    for phase in ("setup", "run", "teardown"):
        data.set_context(first + "|" + phase)
        data.add_lines({str(work / f"{phase}.py"): {1}})
    data.set_context(second + "|run")
    data.add_lines({str(work / "other.py"): {1}})
    data.write()
    monkeypatch.setitem(sys.modules, "stats_loaded_probe", SimpleNamespace(__file__=str(root / "loaded.py")))
    monkeypatch.setitem(sys.modules, "stats_untracked_probe", SimpleNamespace(__file__=str(root / "untracked.py")))
    tracked = set(paths) | {"00_missing.py"}
    found = measured_dependencies(coverage_file, work, root, [first, second], tracked)
    assert found == {
        first: ["global.py", "loaded.py", "run.py", "setup.py", "teardown.py"],
        second: ["global.py", "loaded.py", "other.py"],
    }
    assert measured_dependencies(coverage_file, work, root, ["tests/test_missing.py::test_missing"], tracked) == {}


@pytest.mark.feature("mutation-stats-per-node-dependencies")
def test_measured_dependencies_keep_only_the_test_modules_a_node_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from types import SimpleNamespace

    from coverage import CoverageData

    from scripts.ci_mutation.stats_dependencies import measured_dependencies

    root = tmp_path / "source"
    work = tmp_path / "mutants"
    collected = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/helpers.py"]
    loaded = ["tests/test_imported.py", "scripts/test_names.py"]
    for path in collected + loaded:
        for prefix in (root, work):
            (prefix / path).parent.mkdir(parents=True, exist_ok=True)
            (prefix / path).write_text("value = 1\n")
    coverage_file = tmp_path / "coverage"
    data = CoverageData(basename=str(coverage_file))
    data.set_context("")
    data.add_lines({str(work / path): {1} for path in collected})
    first = "tests/test_a.py::test_a"
    second = "tests/test_b.py::test_b"
    data.set_context(first + "|run")
    data.add_lines({str(work / "tests/test_a.py"): {1}, str(work / "tests/test_c.py"): {1}})
    data.set_context(second + "|run")
    data.add_lines({str(work / "tests/test_b.py"): {1}})
    data.write()
    for path in loaded:
        monkeypatch.setitem(sys.modules, f"stats_probe_{Path(path).stem}", SimpleNamespace(__file__=str(root / path)))
    found = measured_dependencies(coverage_file, work, root, [first, second], set(collected + loaded))
    assert found == {
        first: ["scripts/test_names.py", "tests/helpers.py", "tests/test_a.py", "tests/test_c.py"],
        second: ["scripts/test_names.py", "tests/helpers.py", "tests/test_b.py"],
    }


@pytest.mark.feature("mutation-stats-per-node-dependencies")
def test_measured_dependencies_give_a_node_without_a_context_the_shared_modules(tmp_path: Path) -> None:
    from coverage import CoverageData

    from scripts.ci_mutation.stats_dependencies import measured_dependencies

    root = tmp_path / "source"
    work = tmp_path / "mutants"
    paths = {"shared.py", "run.py", "tests/test_running.py", "tests/test_skipped.py"}
    for path in paths:
        for prefix in (root, work):
            (prefix / path).parent.mkdir(parents=True, exist_ok=True)
            (prefix / path).write_text("value = 1\n")
    first = "tests/test_running.py::test_running"
    second = "tests/test_skipped.py::test_skipped"
    coverage_file = tmp_path / "coverage"
    data = CoverageData(basename=str(coverage_file))
    data.set_context("")
    data.add_lines({str(work / "shared.py"): {1}, str(work / "tests/test_skipped.py"): {1}})
    data.set_context(first + "|run")
    data.add_lines({str(work / "run.py"): {1}, str(work / "tests/test_running.py"): {1}})
    data.write()

    assert measured_dependencies(coverage_file, work, root, [first, second], paths) == {
        first: ["run.py", "shared.py", "tests/test_running.py"],
        second: ["shared.py"],
    }


def place_flake_ledger(tests: Path) -> None:
    (tests / "__init__.py").touch()
    for name in ("flake_ledger.py", "dep_inputs.py", "dep_child.py", "dep_git.py"):
        shutil.copy(Path(__file__).with_name(name), tests)


def stats_recorder_only() -> SimpleNamespace:
    """Stand in for mutmut's Config.get: answer its stats recorder, which reads the config on every trampolined call
    while a mutation run collects stats, and fail every other reader."""
    frame = inspect.currentframe()
    caller = frame.f_back.f_code if frame and frame.f_back else None
    if caller is None or (Path(caller.co_filename).parts[-2:], caller.co_name) != RECORDER:
        raise AssertionError("mutmut config read")
    return SimpleNamespace(source_paths=[], max_stack_depth=-1)


def _statistics_reader_files(child: bool, metadata: bool, fixture: bool) -> tuple[list[str], dict[str, str]]:
    nodes = ["tests/test_sample.py::test_nonreader", "tests/test_sample.py::test_reader"]
    sample = 'from pathlib import Path\ndef value():\n    return 1\ndef read_map():\n    return Path("feature-map.json").read_text()\n'
    if fixture:
        nodes.append("tests/test_sample.py::test_other_reader")
    if metadata:
        sample = (
            "from pathlib import Path\nimport os\ndef value():\n    return 1\ndef read_map():\n"
            '    return "before" if (Path(os.environ["MUTATION_STATS_ROOT"]) / "feature-map.json").stat().st_size == 6 else "after"\n'
        )
    if child:
        code = "from pathlib import Path; print(Path('dynamic-' + 'input.json').read_text(), end='')"
        sample = (
            "from pathlib import Path\nimport subprocess, sys\ndef value():\n    return 1\ndef read_map():\n"
            f"    assert subprocess.check_output([sys.executable, '-c', {code!r}], text=True) in {{'before', 'after'}}\n"
            '    return Path("feature-map.json").read_text()\n'
        )
    files = {
        "scripts/sample.py": sample,
        "tests/test_sample.py": (
            "from scripts.sample import value, read_map\nfrom scripts import untracked\n"
            "def test_nonreader():\n    assert value() == 1\n"
            "def test_reader():\n    assert value() == 1\n    assert read_map() in {'before', 'after'}\n"
        ),
        "feature-map.json": "before",
        "dynamic-input.json": "before",
    }
    if fixture:
        files["tests/test_sample.py"] = (
            "import pytest\nfrom scripts.sample import value, read_map\n"
            "@pytest.fixture(scope='session')\ndef cached():\n    return read_map()\n"
            "def test_nonreader():\n    assert value() == 1\n"
            "def test_reader(request):\n    assert request.getfixturevalue('cached') in {'before', 'after'}\n"
            "def test_other_reader(request):\n    assert request.getfixturevalue('cached') in {'before', 'after'}\n"
        )
    return nodes, files


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("inherited", ["before", None])
@pytest.mark.parametrize("audited", [False, True])
@pytest.mark.parametrize(
    "child, metadata, fixture",
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True), (True, False, True)],
)
def test_statistics_collect_runtime_dependencies_with_plugin_discovery_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inherited: str | None,
    audited: bool,
    child: bool,
    metadata: bool,
    fixture: bool,
) -> None:
    import os
    import subprocess
    import sys
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats
    from scripts.ci_mutation.stats_cache import collect_cached_stats

    original = tmp_path / "original"
    work = tmp_path / "work"
    nodes, files = _statistics_reader_files(child, metadata, fixture)
    readers = nodes[1:]
    for root in (original, work / "mutants"):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        (root / "scripts/untracked.py").write_text("value = 2\n")
    place_flake_ledger(work / "mutants" / "tests")
    subprocess.run(["git", "init", "-q", str(original)], check=True)
    subprocess.run(["git", "add", *files], cwd=original, check=True)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(original))
    for name in ("COVERAGE_FILE", "DEP_INPUTS_DIR", "DEP_INPUTS_ROOT"):
        if inherited:
            monkeypatch.setenv(name, str(tmp_path / inherited))
        else:
            monkeypatch.delenv(name, raising=False)
    previous = {name: os.environ.get(name) for name in ("DEP_INPUTS_DIR", "DEP_INPUTS_ROOT")}
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "unavailable"))
    exported = []
    calls = []
    parts = []

    class Runner:
        _pytest_add_cli_args = []

        def run_stats(self, *, tests: list[str]) -> int:
            exported.append(os.environ.get("COVERAGE_FILE"))
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", *self._pytest_add_cli_args, *tests],
                cwd=work / "mutants",
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert done.returncode == 0, done.stdout + done.stderr
            return done.returncode

    def collect(chosen: list[str]) -> list[dict]:
        calls.append(chosen)
        engine = SimpleNamespace(
            tests_by_mangled_function_name={"scripts.sample.x_value": set(chosen)},
            duration_by_test={node: 1 for node in chosen},
        )
        output = tmp_path / f"part-{len(calls)}.json"
        collect_shard_stats(
            SimpleNamespace(mutmut=engine), Runner(), chosen, output, str(tmp_path / f"base-{len(calls)}")
        )
        result = json.loads(output.read_text())
        parts.append(result)
        return [result if audited else {name: value for name, value in result.items() if name != "reads"}]

    cache = tmp_path / "cache"
    before = collect_cached_stats(original, cache, {}, nodes, [], collect)
    for root in (original, work / "mutants"):
        (root / "feature-map.json").write_text("after")
    after = collect_cached_stats(original, cache, {}, nodes, [], collect)
    assert calls == [nodes, readers if audited else nodes]
    assert exported == [None, None]
    assert (
        tmp_path / "part-1.coveragerc"
    ).read_text() == f"[run]\ndata_file = {(tmp_path / 'part-1.coverage').resolve()}\n"
    assert previous == {name: os.environ.get(name) for name in previous}
    read = ["dynamic-input.json", "feature-map.json"] if child else ["feature-map.json"]
    expected = {nodes[0]: [], **dict.fromkeys(readers, read)}
    assert parts[0]["reads"] == expected
    assert parts[1]["reads"] == ({node: expected[node] for node in readers} if audited else expected)
    assert parts[0]["status"] == parts[1]["status"] == 0
    assert parts[0]["durations"] == {node: 1 for node in nodes}
    assert "scripts/sample.py" in parts[0]["dependencies"][nodes[0]]
    assert "tests/test_sample.py" in parts[0]["dependencies"][nodes[0]]
    assert "scripts/untracked.py" not in parts[0]["dependencies"][nodes[0]]
    assert all(set(read).isdisjoint(paths) for paths in parts[0]["dependencies"].values())
    reused = [node for row in after if row.get("reused") for node in row["durations"]]
    assert reused == ([nodes[0]] if audited else [])
    selected = {
        name: sorted({node for row in after for node in row["tests"].get(name, [])}) for name in before[0]["tests"]
    }
    assert selected == before[0]["tests"]
    assert all(row["status"] == 0 for row in before + after)
    if reports := os.environ.get("PROOF_REPORT_DIR"):
        target = Path(reports)
        target.mkdir(parents=True, exist_ok=True)
        (target / f"stats-real-audit-{inherited}-{audited}-{child}-{metadata}-{fixture}.json").write_text(
            json.dumps(
                {
                    "policy": "observed" if audited else "legacy",
                    "child": child,
                    "metadata": metadata,
                    "fixture": fixture,
                    "nodes": nodes,
                    "calls": calls,
                    "reads": [part["reads"] for part in parts],
                    "dependencies": [part["dependencies"] for part in parts],
                    "reused": reused,
                    "share": len(reused) / len(nodes),
                    "selections": selected,
                    "verdicts": {node: row["status"] for row in after for node in row["durations"]},
                }
            )
        )
    if child and audited:
        for root in (original, work / "mutants"):
            (root / "dynamic-input.json").write_text("after")
        collect_cached_stats(original, cache, {}, nodes, [], collect)
        assert len(calls) == 3
        assert calls[-1] == readers


@pytest.mark.feature("mutation-stats-resource-reads")
def test_a_measured_node_without_an_audit_row_keeps_its_python_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from types import SimpleNamespace

    from scripts.ci_mutation import selection, stats_dependencies

    (tmp_path / "sample.py").write_text("value = 1\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "sample.py"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(tmp_path))
    node = "tests/test_sample.py::test_missing"
    monkeypatch.setattr(selection, "run_stats_with_flake_ledger", lambda *args: 0)
    monkeypatch.setattr(stats_dependencies, "measured_dependencies", lambda *args: {node: ["sample.py"]})
    runner = SimpleNamespace(mutmut=SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={node: 1}))
    output = tmp_path / "part.json"
    selection.collect_shard_stats(runner, SimpleNamespace(_pytest_add_cli_args=[]), [node], output, "base")
    result = json.loads(output.read_text())
    assert result["reads"] == {}
    assert result["dependencies"] == {node: ["sample.py"]}


@pytest.mark.feature("mutation-stats-per-node-dependencies")
def test_a_stats_bucket_with_a_test_skipped_by_a_mark_records_dependencies_for_every_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess
    import sys
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats

    original = tmp_path / "original"
    work = tmp_path / "work"
    running = "tests/test_sample.py::test_value"
    skipped = "tests/test_sample.py::test_skipped"
    files = {
        "scripts/sample.py": "def value() -> int:\n    return 1\n",
        "scripts/shared.py": "value = 2\n",
        "tests/test_sample.py": (
            "import pytest\n"
            "from scripts import shared\n"
            "from scripts.sample import value\n"
            "def test_value() -> None:\n"
            "    assert value() == 1\n"
            '@pytest.mark.skip(reason="stats context regression")\n'
            "def test_skipped() -> None:\n"
            "    assert shared.value == 2\n"
        ),
    }
    for root in (original, work / "mutants"):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
    place_flake_ledger(work / "mutants" / "tests")
    subprocess.run(["git", "init", "-q", str(original)], check=True)
    subprocess.run(["git", "add", *files], cwd=original, check=True)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(original))
    monkeypatch.delenv("COVERAGE_FILE", raising=False)
    engine = SimpleNamespace(
        tests_by_mangled_function_name={"scripts.sample.x_value": {running}},
        duration_by_test={running: 1, skipped: 0},
    )

    class Runner:
        _pytest_add_cli_args: list[str] = []

        def run_stats(self, *, tests: list[str]) -> int:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", *self._pytest_add_cli_args, *tests],
                cwd=work / "mutants",
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert done.returncode == 0, done.stdout + done.stderr
            return done.returncode

    output = tmp_path / "part.json"
    collect_shard_stats(
        SimpleNamespace(mutmut=engine), Runner(), ["tests/test_sample.py"], output, str(tmp_path / "base")
    )
    result = json.loads(output.read_text())
    assert result["status"] == 0
    assert result["durations"] == {running: 1, skipped: 0}
    assert result["dependencies"] == {
        running: ["scripts/sample.py", "scripts/shared.py", "tests/test_sample.py"],
        skipped: ["scripts/sample.py", "scripts/shared.py"],
    }


def test_a_stats_bucket_of_only_wall_clock_tests_collects_nothing_and_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess
    import sys
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats

    work = tmp_path / "work"
    test = work / "mutants" / "tests" / "test_sample.py"
    test.parent.mkdir(parents=True)
    test.write_text("import pytest\n@pytest.mark.wall_clock\ndef test_value():\n    assert True\n")
    place_flake_ledger(test.parent)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    codes = []

    class Runner:
        _pytest_add_cli_args = []

        def run_stats(self, *, tests):
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", *self._pytest_add_cli_args, *tests],
                cwd=work / "mutants",
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=30,
            )
            codes.append(done.returncode)
            return done.returncode

    output = tmp_path / "part.json"
    node = "tests/test_sample.py::test_value"
    collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), [node], output, str(tmp_path / "base"))
    result = json.loads(output.read_text())
    assert codes == [pytest.ExitCode.NO_TESTS_COLLECTED]
    assert result["status"] == 0
    assert result["durations"] == {}
    assert result["files"] == [node]


def test_a_stats_rerun_passes_a_class_based_property_test_on_its_fresh_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess
    import sys
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats

    root = Path(__file__).resolve().parents[1]
    work = tmp_path / "work"
    work.mkdir()
    module = work / "test_rerun_property.py"
    module.write_text(
        "from hypothesis import given, strategies as st\n"
        "from tests.context.test_guard_properties import property_settings\n"
        "class TestRerun:\n"
        "    @property_settings\n"
        "    @given(value=st.integers())\n"
        "    def test_value(self, request, value):\n"
        "        assert request.node.execution_count > 1\n"
    )
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("PY_IGNORE_IMPORTMISMATCH", os.environ.get("PY_IGNORE_IMPORTMISMATCH", ""))
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    outputs: list[str] = []

    class Runner:
        _pytest_add_cli_args: list[str] = []

        def run_stats(self, *, tests: list[str]) -> int:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", *self._pytest_add_cli_args, *tests],
                cwd=root,
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=30,
            )
            outputs.append(done.stdout + done.stderr)
            return done.returncode

    output = tmp_path / "part.json"
    collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), [str(module)], output, str(tmp_path / "base"))
    assert json.loads(output.read_text())["status"] == 0, outputs
    assert "1 passed" in outputs[0] and "1 rerun" in outputs[0], outputs


def stats_bucket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> tuple[Path, list[str]]:
    import os
    import subprocess
    import sys
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats

    root = Path(__file__).resolve().parents[1]
    work = tmp_path / "work"
    work.mkdir()
    module = work / "test_bucket.py"
    module.write_text(source)
    monkeypatch.chdir(work)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("PY_IGNORE_IMPORTMISMATCH", os.environ.get("PY_IGNORE_IMPORTMISMATCH", ""))
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    outputs: list[str] = []

    class Runner:
        _pytest_add_cli_args: list[str] = []

        def run_stats(self, *, tests: list[str]) -> int:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-x", "-q", *self._pytest_add_cli_args, *tests],
                cwd=root,
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=60,
            )
            outputs.append(done.stdout + done.stderr)
            return done.returncode

    output = tmp_path / "stats-0.json"
    collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), [str(module)], output, str(tmp_path / "base"))
    return output, outputs


@pytest.mark.feature("mutation-stats-flake-ledger")
def test_a_stats_bucket_records_a_test_that_fails_once_then_passes_its_rerun_in_the_flake_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = tmp_path / "attempts"
    output, outputs = stats_bucket(
        tmp_path,
        monkeypatch,
        "from pathlib import Path\n"
        "def test_value():\n"
        f"    attempts = Path({str(attempts)!r})\n"
        "    first = not attempts.exists()\n"
        "    attempts.touch()\n"
        "    assert not first, 'first attempt fails'\n",
    )
    result = json.loads(output.read_text())
    assert result["status"] == 0, outputs
    assert set(result) == {"status", "cpu", "memory", "tests", "durations", "files", "modules"}
    assert result["memory"]["virtual_bytes"] >= result["memory"]["resident_bytes"] > 0
    rows = [json.loads(line) for line in output.with_suffix(".flakes.jsonl").read_text().splitlines()]
    assert [(row["test"].rpartition("/")[2], row["outcome"], row["attempts"]) for row in rows] == [
        ("test_bucket.py::test_value", "flaky", 2)
    ], outputs
    assert len(rows[0]["errors"]) == 1 and "first attempt fails" in rows[0]["errors"][0]
    assert "first attempt fails" in rows[0]["tracebacks"][0]
    assert "Retry failure reports: " in outputs[0], outputs


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_a_stats_bucket_names_every_failing_test_in_one_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation.runner import failing_tests

    source = (
        "import pytest\n\n\n@pytest.mark.parametrize('case', range(4))\ndef test_case(case):\n    assert case % 2\n"
    )
    output, outputs = stats_bucket(tmp_path, monkeypatch, source)
    log = tmp_path / "run.log"
    log.write_text(outputs[0])
    named = [told.partition(" - ")[0].partition("::")[2] for told in failing_tests(log)]
    assert named == ["test_case[0]", "test_case[2]"], outputs
    assert json.loads(output.read_text())["status"] == 1


@pytest.mark.feature("mutation-stats-flake-ledger")
def test_a_stats_bucket_with_no_rerun_points_the_flake_ledger_beside_its_output_and_writes_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen"
    stale = tmp_path / "stats-0.flakes.jsonl"
    stale.write_text('{"test": "an earlier run"}\n')
    output, outputs = stats_bucket(
        tmp_path,
        monkeypatch,
        "import os\n"
        "from pathlib import Path\n"
        "def test_value():\n"
        f"    Path({str(seen)!r}).write_text(os.environ['CI_FLAKES'])\n",
    )
    assert json.loads(output.read_text())["status"] == 0, outputs
    assert seen.read_text() == str(stale)
    assert not stale.exists()
    assert "Retry failure reports" not in outputs[0], outputs


@pytest.mark.feature("mutation-stats-flake-ledger")
@pytest.mark.parametrize("caller", ["caller-flakes.jsonl", "", None])
@pytest.mark.parametrize("fails", [False, True])
def test_a_stats_bucket_gives_the_caller_back_its_flake_ledger_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str | None, fails: bool
) -> None:
    import os
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import collect_shard_stats

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("PY_IGNORE_IMPORTMISMATCH", os.environ.get("PY_IGNORE_IMPORTMISMATCH", ""))
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    if caller is None:
        monkeypatch.delenv("CI_FLAKES", raising=False)
    else:
        monkeypatch.setenv("CI_FLAKES", caller)
    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    seen: list[str | None] = []

    class Runner:
        _pytest_add_cli_args: list[str] = []

        def run_stats(self, *, tests: list[str]) -> int:
            seen.append(os.environ.get("CI_FLAKES"))
            if fails:
                os.environ.pop("CI_FLAKES")
                raise RuntimeError("stats failed")
            return 0

    output = tmp_path / "stats-0.json"
    if fails:
        with pytest.raises(RuntimeError, match="stats failed"):
            collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), [], output, str(tmp_path / "base"))
    else:
        collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), [], output, str(tmp_path / "base"))
    assert seen == [str(tmp_path / "stats-0.flakes.jsonl")]
    assert os.environ.get("CI_FLAKES") == caller


@pytest.mark.feature("mutation-stats-flake-ledger")
@pytest.mark.parametrize("mutants", [False, True])
@pytest.mark.parametrize(
    "rows", [[], ['{"test": "a::t", "outcome": "flaky"}\n', '{"test": "b::t", "outcome": "failed"}\n']]
)
def test_a_collected_stats_part_keeps_its_bucket_flake_rows_beside_the_part_and_out_of_the_stats_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[str], mutants: bool
) -> None:
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import load_or_collect_stats

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(tmp_path))
    (tmp_path / "changed-lines.json").write_text(json.dumps({"scripts/a.py": {"lines": [1]}}))
    config = SimpleNamespace(source_paths=[Path("scripts")], pytest_add_cli_args_test_selection=["tests/test_a.py"])
    runner = SimpleNamespace(
        Config=SimpleNamespace(get=lambda: config),
        SourceFileMutationData=lambda **kwargs: SimpleNamespace(
            load=lambda: None, exit_code_by_key={"m": None} if mutants else {}
        ),
    )
    results = [{"status": 0, "tests": {}, "durations": {}, "cpu": 0}]
    options: list[list[str]] = []

    def cached(
        root: Path,
        folder: Path,
        scope: dict[str, list[int]],
        files: list[str],
        given: list[str],
        collect: Callable[[list[str]], list[dict[str, object]]],
    ) -> list[dict[str, object]]:
        options.append(list(given))
        for index, row in enumerate(rows):
            Path(f"stats-{index}.flakes.jsonl").write_text(row)
        return results

    monkeypatch.setattr("scripts.ci_mutation.stats_cache.collect_cached_stats", cached)
    folder = tmp_path / ".mutation-stats" / "group-0"
    with pytest.raises(SystemExit) as done:
        load_or_collect_stats(
            runner,
            SimpleNamespace(_pytest_add_cli_args=["-q"]),
            ["scripts/a.py"],
            "collect",
            (str(folder / "part-0.json"), "key", "0", "1"),
        )
    assert done.value.code == 0
    assert options == ([["-q"]] if mutants else [])
    assert (folder / "flakes-0.jsonl").read_text() == ("".join(rows) if mutants else "")
    assert load_parts(folder, "key") == (results if mutants else [], "")


@pytest.mark.wall_clock
def test_a_stats_bucket_returns_while_a_test_left_a_thread_running(tmp_path, monkeypatch):
    import threading
    import time
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import run_stats_buckets

    node = "tests/test_sample.py::test_value"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)

    class Runner:
        _pytest_add_cli_args = []

        def run_stats(self, *, tests):
            threading.Thread(target=time.sleep, args=(60,)).start()
            engine.duration_by_test[node] = 1
            return 0

    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    started = time.monotonic()
    results = run_stats_buckets(SimpleNamespace(mutmut=engine), Runner(), [["tests/test_sample.py"]], tmp_path)
    assert time.monotonic() - started < 30
    assert [result["status"] for result in results] == [0]
    assert results[0]["durations"] == {node: 1}
    assert results[0]["files"] == ["tests/test_sample.py"]


@pytest.mark.wall_clock
def test_a_failing_stats_bucket_reports_exit_one_and_its_error_while_a_thread_runs(tmp_path, monkeypatch, capfd):
    import threading
    import time
    from types import SimpleNamespace

    from scripts.ci_mutation.selection import run_stats_buckets

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)

    class Runner:
        _pytest_add_cli_args = []

        def run_stats(self, *, tests):
            threading.Thread(target=time.sleep, args=(60,)).start()
            raise RuntimeError("stats broke")

    engine = SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={})
    started = time.monotonic()
    with pytest.raises(SystemExit) as stopped:
        run_stats_buckets(SimpleNamespace(mutmut=engine), Runner(), [["tests/test_sample.py"]], tmp_path)
    assert time.monotonic() - started < 30
    assert stopped.value.code == 1
    output = capfd.readouterr()
    assert "failed to collect stats. runner returned [1]" in output.out
    assert "RuntimeError: stats broke" in output.err


def test_a_stats_bucket_passes_its_arguments_and_exits_zero_or_one_in_process(monkeypatch, capfd):
    from scripts.ci_mutation import selection

    arguments = (object(), object(), ["tests/test_sample.py"], Path("stats-0.json"), "base")
    calls = []

    class Exited(Exception):
        pass

    def exit_now(code):
        raise Exited(code)

    def collect(*given):
        calls.append(given)
        if len(calls) == 2:
            raise RuntimeError("stats broke")

    monkeypatch.setattr(selection, "collect_shard_stats", collect)
    monkeypatch.setattr(selection.os, "_exit", exit_now)
    codes = []
    for _ in range(2):
        with pytest.raises(Exited) as exited:
            selection.collect_and_exit(*arguments)
        codes.append(exited.value.args[0])
    assert codes == [0, 1]
    assert calls == [arguments, arguments]
    assert "RuntimeError: stats broke" in capfd.readouterr().err
