import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_mutation.stats import SharedStats, load_parts, split_key, stats_key, write_part
from scripts.ci_mutation.stats_cache import PHASE, phase

PHASES = ("workspace preparation", "collector startup", "mutant generation", "cache graph", "test run", "cache save")
LINE = re.compile(rf"{PHASE} ([a-z ]+) \d+\.\d\d s")


def _phases(text: str) -> list[str]:
    return [match[1] for line in text.splitlines() if (match := LINE.fullmatch(line))]


def _prepare(root: Path, work: Path, paths: list[str], tests: list[str]) -> None:
    work.mkdir(parents=True, exist_ok=True)


def _collect_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: dict[str, Any], cached: bool = True
) -> tuple[Path, Path]:
    from scripts.ci_mutation.selection import load_or_collect_stats

    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/sample.py").write_text("def sample():\n    return 1\n")
    (root / "test_sample.py").write_text(
        "from scripts.sample import sample\n\n\ndef test_sample():\n    assert sample()\n"
    )
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "add", "scripts/sample.py", "test_sample.py"], cwd=root, check=True)
    (root / "changed-lines.json").write_text(
        json.dumps({"scripts/sample.py": {"lines": [2], "tests": ["test_sample.py"]}})
    )
    monkeypatch.chdir(root)
    if cached:
        monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cache"))
    else:
        monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(root))
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr("os.sched_getaffinity", lambda pid: {0})

    def buckets(engine: Any, test_runner: Any, shards: list[list[str]], work: Path) -> list[dict[str, Any]]:
        assert shards == [["test_sample.py"]]
        return [result]

    monkeypatch.setattr("scripts.ci_mutation.selection.run_stats_buckets", buckets)
    monkeypatch.setattr("scripts.ci_mutation.selection.stats_shards", lambda root, files, workers: [files])
    config = SimpleNamespace(source_paths=[Path("scripts")], pytest_add_cli_args_test_selection=["test_sample.py"])
    runner = SimpleNamespace(
        SourceFileMutationData=lambda **kwargs: SimpleNamespace(load=lambda: None, exit_code_by_key={"m": None}),
        Config=SimpleNamespace(get=lambda: config),
    )
    output = root / "stats/part-0.json"
    with pytest.raises(SystemExit, match="0"):
        load_or_collect_stats(
            runner,
            SimpleNamespace(_pytest_add_cli_args=["-q"]),
            ["scripts/sample.py"],
            "collect",
            (str(output), "key", "0", "1"),
        )
    return root, output


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_collected_stats_part_keeps_its_key_split_and_function_to_tests_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.selection import split_files

    result = {
        "status": 0,
        "tests": {"scripts.sample.x_sample": ["test_sample.py::test_one", "test_sample.py::test_sample"]},
        "durations": {"test_sample.py::test_one": 0.25, "test_sample.py::test_sample": 0.5},
        "cpu": 1.5,
    }
    root, output = _collect_part(tmp_path, monkeypatch, result)
    assert json.loads(output.read_text()) == {
        "key": "key",
        "part": 0,
        "parts": 1,
        "results": [result],
        "split": split_key(split_files(root, ["test_sample.py"], 1)),
    }


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_collected_stats_part_times_each_stats_process_phase_once_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = {
        "status": 0,
        "tests": {"scripts.sample.x_sample": ["test_sample.py::test_sample"]},
        "durations": {"test_sample.py::test_sample": 0.5},
        "cpu": 1.0,
    }
    _collect_part(tmp_path, monkeypatch, result)
    assert _phases(capsys.readouterr().out) == list(PHASES[1:])


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_phase_line_names_its_phase_and_the_seconds_since_it_started(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("scripts.ci_mutation.stats_cache.time", SimpleNamespace(monotonic=lambda: 12.5))
    phase("cache graph", 10.25)
    assert capsys.readouterr().out == "Mutation stats phase: cache graph 2.25 s\n"


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_stats_part_without_the_stats_cache_writes_the_same_part_and_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_mutation.selection import split_files

    result = {
        "status": 0,
        "tests": {"scripts.sample.x_sample": ["test_sample.py::test_one", "test_sample.py::test_sample"]},
        "durations": {"test_sample.py::test_one": 0.25, "test_sample.py::test_sample": 0.5},
        "cpu": 1.5,
    }
    root, output = _collect_part(tmp_path, monkeypatch, result, cached=False)
    assert json.loads(output.read_text()) == {
        "key": "key",
        "part": 0,
        "parts": 1,
        "results": [result],
        "split": split_key(split_files(root, ["test_sample.py"], 1)),
    }
    assert not (tmp_path / "cache").exists()
    assert _phases(capsys.readouterr().out) == ["collector startup", "mutant generation", "test run"]


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_stats_part_prints_workspace_preparation_then_echoes_each_stats_process_phase_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_mutation.runner import mutate_files

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int:
        lines = [f"Mutation stats phase: {name} 1.25 s\n" for name in PHASES[1:]]
        log.write_text("collected 3 items\n" + "".join(lines))
        return 0

    monkeypatch.setattr("scripts.ci_mutation.runner.prepare_workspace", _prepare)
    monkeypatch.setattr("scripts.ci_mutation.runner.run_process", process)
    selected = {"hooks/sample.py": ({2}, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "abc", (0, 1))
    assert mutate_files(tmp_path, tmp_path / "work", selected, 1e9, (0, 1), stats) == ({"hooks/sample.py": []}, "")
    assert _phases(capsys.readouterr().out) == list(PHASES)


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_the_inline_shard_mutates_from_the_part_its_own_stats_run_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.runner import mutate_files

    results = [
        {
            "status": 0,
            "tests": {"hooks.sample.x_f": ["tests/test_sample.py::test_one", "tests/test_sample.py::test_two"]},
            "durations": {"tests/test_sample.py::test_one": 1.0, "tests/test_sample.py::test_two": 0.5},
            "cpu": 1.0,
        }
    ]
    commands: list[list[str]] = []

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int:
        commands.append(command)
        if "collect" in command:
            output, key, index, total = command[command.index("collect") + 1 :]
            write_part(Path(output), key, (int(index), int(total)), results, "split")
        if command[2] == "scripts.ci_mutation.report":
            (cwd / "results.json").write_text(json.dumps({"hooks/sample.py": [{"status": "killed"}]}))
        return 0

    monkeypatch.setattr("scripts.ci_mutation.runner.prepare_workspace", _prepare)
    monkeypatch.setattr("scripts.ci_mutation.runner.run_process", process)
    selected = {"hooks/sample.py": ({2}, ["tests/test_sample.py"])}
    collecting = SharedStats(tmp_path / "stats", "abc", (0, 1))
    mutating = SharedStats(tmp_path / "stats", "abc")
    assert mutate_files(tmp_path, tmp_path / "stats-work", selected, 1e9, (0, 1), collecting) == (
        {"hooks/sample.py": []},
        "",
    )
    assert mutate_files(tmp_path, tmp_path / "work", selected, 1e9, (0, 1), mutating) == (
        {"hooks/sample.py": [{"status": "killed"}]},
        "",
    )
    assert load_parts(mutating.folder, stats_key("abc", selected)) == (results, "")
    assert json.loads((tmp_path / "work/shared-stats.json").read_text()) == results
    assert commands[1][-2:] == ["reuse", str(tmp_path / "work/shared-stats.json")]


@pytest.mark.feature("mutation-stats-inline-one-pass")
def test_a_stats_bucket_writes_every_test_of_each_function_into_its_function_to_tests_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.selection import collect_shard_stats

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUTANT_UNDER_TEST", os.environ.get("MUTANT_UNDER_TEST", ""))
    monkeypatch.setenv("PY_IGNORE_IMPORTMISMATCH", os.environ.get("PY_IGNORE_IMPORTMISMATCH", ""))
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    durations = {"tests/test_a.py::test_two": 2.0, "tests/test_a.py::test_one": 1.0, "tests/test_b.py::test_b": 0.5}
    engine = SimpleNamespace(
        tests_by_mangled_function_name={
            "scripts.sample.x_f": {"tests/test_a.py::test_two", "tests/test_a.py::test_one"},
            "scripts.sample.x_g": {"tests/test_b.py::test_b"},
        },
        duration_by_test=durations,
    )

    class Runner:
        _pytest_add_cli_args: list[str] = []

        def run_stats(self, *, tests: list[str]) -> int:
            return 0

    output = tmp_path / "stats-0.json"
    tests = ["tests/test_a.py", "tests/test_b.py"]
    collect_shard_stats(SimpleNamespace(mutmut=engine), Runner(), tests, output, str(tmp_path / "base"))
    result = json.loads(output.read_text())
    assert result["tests"] == {
        "scripts.sample.x_f": ["tests/test_a.py::test_one", "tests/test_a.py::test_two"],
        "scripts.sample.x_g": ["tests/test_b.py::test_b"],
    }
    assert result["durations"] == durations
