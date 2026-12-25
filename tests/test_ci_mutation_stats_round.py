"""The mutation statistics round runs its shared tests to the end: a test fails there only for what it checks, never
for the Docker-less batch runner or for reading the trampolined copies mutmut writes under mutants/."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_tests_that_run_the_docker_cli_directly_or_through_a_helper_need_docker(tmp_path: Path) -> None:
    from scripts.ci_mutation.browser import needs_docker

    folder = tmp_path / "tests"
    folder.mkdir()
    (folder / "test_plain.py").write_text("import subprocess\nsubprocess.run(['git', 'docker'])\n")
    (folder / "test_compose.py").write_text("from tests.compose import up\n")
    (folder / "compose.py").write_text("COMMAND = ['docker', 'compose', 'up']\n")
    assert needs_docker(tmp_path, ["tests/test_plain.py"]) is False
    assert needs_docker(tmp_path, ["tests/test_compose.py"]) is True
    assert needs_docker(tmp_path, ["tests/test_plain.py", "tests/test_compose.py"]) is True


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_mutation_stats_takes_the_docker_pool_when_the_plan_selects_docker_tests() -> None:
    from tests.test_ci_anton_runners import event, resolve

    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert jobs["mutation-plan"]["outputs"]["docker"] == "${{ steps.plan.outputs.docker }}"
    runs_on = jobs["mutation-stats"]["runs-on"]
    trusted = event("workflow_dispatch", ref="refs/heads/dev")
    assert resolve(runs_on, {"mutation-plan.docker": "true"}, **trusted) == "anton-oss"
    assert resolve(runs_on, {"mutation-plan.docker": "false"}, **trusted) == "anton-oss-batch"


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_hold_discovery_reads_the_tracked_module_beside_a_mutants_copy(tmp_path: Path) -> None:
    from tests.swarm import hold_discovery

    tracked = tmp_path / "scripts" / "hub" / "admission.py"
    mutated = tmp_path / "mutants" / "scripts" / "hub" / "admission.py"
    assert hold_discovery.tracked(mutated, tmp_path / "mutants") == tracked
    assert hold_discovery.tracked(tracked, tmp_path) == tracked


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_import_write_walk_reads_the_tracked_tests_beside_a_mutants_copy(tmp_path: Path) -> None:
    from tests import test_import_time_writes

    assert test_import_time_writes.tracked_tests(tmp_path / "mutants" / "tests") == tmp_path / "tests"
    assert test_import_time_writes.tracked_tests(tmp_path / "tests") == tmp_path / "tests"


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_timeout_rescan_ignores_a_changed_ci_helper_in_the_work_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import test_ci_semgrep

    repo = tmp_path / "repo"
    (repo / ".github").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / ".github" / "run.yml").write_text("run: python -m tests.helper\n")
    (repo / "tests" / "helper.py").write_text("VALUE = 1\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "helper"], check=True)
    (repo / "tests" / "helper.py").write_text("VALUE = 2\n")
    monkeypatch.chdir(repo)
    run = tmp_path / "run"
    run.mkdir()
    assert test_ci_semgrep._findings(run, test_ci_semgrep.TIMEOUTS_ONLY, 0) == (0, 1)


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_a_workspace_that_selects_a_locked_test_passes_the_locked_config_scan(tmp_path: Path) -> None:
    from scripts import locked_tests
    from scripts.ci_mutation.runner import prepare_workspace

    root, work = tmp_path / "repo", tmp_path / "work"
    locked = locked_tests.LOCKED[0]
    (root / locked).parent.mkdir(parents=True)
    (root / locked).write_text("def test_kept():\n    assert True\n")
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\nasyncio_mode = "auto"\n')
    work.mkdir()
    prepare_workspace(root, work, ["hooks/sample.py"], [locked])
    assert (work / locked).is_file()
    assert locked_tests.unlocking_configs(work) == []


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_engine_takes_every_selected_test_from_the_selection_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import selection

    changes = {
        "scripts/a.py": {"lines": [1], "tests": ["tests/test_b.py", "tests/test_a.py"]},
        "scripts/b.py": {"lines": [1], "tests": ["tests/test_b.py", "tests/test_c.py"]},
    }
    lines = tmp_path / "lines.json"
    lines.write_text(json.dumps(changes))
    config = SimpleNamespace(pytest_add_cli_args_test_selection=[])
    seen: list[list[str]] = []
    runner = SimpleNamespace(
        Config=SimpleNamespace(get=lambda: config),
        PytestRunner=type("PytestRunner", (), {"run_tests": Mock(), "execute_pytest": Mock()}),
        collect_source_file_mutation_data=None,
        cli=lambda args: seen.append(config.pytest_add_cli_args_test_selection),
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setitem(sys.modules, "mutmut", SimpleNamespace(__main__=runner))
    for name in [name for name in sys.modules if name == "scripts" or name.startswith("scripts.")]:
        monkeypatch.setitem(sys.modules, name, sys.modules[name])
    selection.run_selected(lines, (0, 1))
    assert seen == [["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]]


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_install_walk_reads_the_tracked_module_beside_a_mutants_copy(tmp_path: Path) -> None:
    from tests import test_ci_test_dependencies as walk

    build = (
        "def build(uv, tree):\n"
        f"    constraints = ['--constraint', str(tree / {walk.LOCK!r})]\n"
        "    return [uv, 'pip', 'install', *constraints, '-r', str(tree / 'pyproject.toml')]\n"
    )
    mutants = tmp_path / "mutants"
    for root, text in ((tmp_path, build), (mutants, build + build.replace("build", "x_build__mutmut_1"))):
        module = root / "scripts" / "ci_plant" / "venvs.py"
        module.parent.mkdir(parents=True)
        module.write_text(text)
        (root / walk.LOCK).parent.mkdir(parents=True)
        (root / walk.LOCK).write_text("ruff==0.15.12\n")
    assert walk._floating_ci_installs(mutants) == walk._floating_ci_installs(tmp_path) == []


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_a_repository_link_stays_a_link_in_the_workspace_and_in_the_mutants_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import runner, selection

    root, work = tmp_path / "repo", tmp_path / "work"
    for name, text in {
        "scripts/packaging/policy.json": "{}\n",
        "docker/swarm-node/health.py": "VALUE = 1\n",
        "tests/test_plain.py": "def test_kept():\n    assert True\n",
        "pyproject.toml": '[tool.pytest.ini_options]\nasyncio_mode = "auto"\n',
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    policy = Path("docker/swarm-node/policy.json")
    target = Path("../../scripts/packaging/policy.json")
    (root / policy).symlink_to(target)
    work.mkdir()
    runner.prepare_workspace(root, work, ["hooks/sample.py"], ["tests/test_plain.py"])
    assert (work / policy).readlink() == target
    for name in ("scripts", "docker"):
        shutil.copytree(work / name, work / "mutants" / name)
    copied = work / "mutants" / policy
    assert not copied.is_symlink()
    monkeypatch.chdir(work)
    selection.restore_links()
    assert copied.readlink() == target
    assert copied.read_text() == "{}\n"
    assert (work / "mutants" / "docker/swarm-node/health.py").read_text() == "VALUE = 1\n"
    selection.restore_links()
    assert copied.readlink() == target


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_a_tree_with_a_link_copies_while_the_round_records_what_a_test_reads(tmp_path: Path) -> None:
    import os

    from tests.dep_inputs import DepInputs

    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "policy.json").write_text("{}\n")
    (tree / "linked.json").symlink_to("policy.json")
    before = os.stat, os.supports_follow_symlinks
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    recorder.observe_metadata()
    try:
        assert os.stat is not before[0]
        shutil.copytree(tree, tmp_path / "copy", symlinks=True)
    finally:
        recorder.metadata_patches.undo()
    assert (tmp_path / "copy/linked.json").readlink() == Path("policy.json")
    assert (os.stat, os.supports_follow_symlinks) == before


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_planted_fault_test_counts_its_text_in_the_tracked_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import test_ci_workflow

    for name in ("scripts/swarm_ledger/repository/mutation.py", "scripts/swarm_ledger/static/js/chat.js"):
        text = test_ci_workflow.tracked(ROOT / name, ROOT).read_text()
        for root, copies in ((tmp_path, 1), (tmp_path / "mutants", 8)):
            (root / name).parent.mkdir(parents=True)
            (root / name).write_text(text * copies)
    monkeypatch.setattr(test_ci_workflow, "_ROOT", tmp_path / "mutants")
    test_ci_workflow.test_equivalence_plants_each_fault_in_a_file_that_exists()


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_artifact_checker_walk_reads_the_imports_of_the_tracked_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import test_ci_artifact_sanity_step as step

    for root, text in ((tmp_path, "import yaml\n"), (tmp_path / "mutants", "import mutmut\nimport yaml\n")):
        (root / step.CHECKER).parent.mkdir(parents=True)
        (root / step.CHECKER).write_text(text)
    monkeypatch.setattr(step, "ROOT", tmp_path / "mutants")
    assert step._checker_packages() == {"yaml"}


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
def test_several_workers_collect_the_ids_one_worker_collects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation.selection import collect_test_ids

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    for name in "abc":
        (tmp_path / f"test_{name}.py").write_text(
            f"import os\nfrom pathlib import Path\nPath('{name}.pid').write_text(str(os.getpid()))\n"
            "def test_one(): pass\ndef test_two(): pass\n"
        )
    runner = SimpleNamespace(_pytest_add_cli_args=[])
    entries = ["test_c.py", "test_a.py::test_two", "test_b.py", "test_a.py::test_one"]
    alone = collect_test_ids(runner, entries)
    assert alone == [f"test_{name}.py::test_{case}" for name in "abc" for case in ("one", "two")]
    assert collect_test_ids(runner, entries, 3) == alone
    assert len({(tmp_path / f"{name}.pid").read_text() for name in "abc"}) == 3
    with pytest.raises(SystemExit) as failed:
        collect_test_ids(runner, ["test_a.py", "test_b.py", "test_c.py::test_missing"], 3)
    assert failed.value.code == 1


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
def test_a_part_collects_the_ids_of_heavy_files_only_and_still_divides_every_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import selection

    (tmp_path / "tests").mkdir()
    files = [f"tests/test_{name}.py" for name in ("heavy", "light", "new")]
    for path in files:
        (tmp_path / path).write_text("def test_one(): pass\n\n\nasync def test_two(): pass\n")
    durations = {f"{files[0]}::test_one": 20.0, f"{files[0]}::test_two": 20.0, f"{files[1]}::test_one": 2.0}
    (tmp_path / ".test_durations").write_text(json.dumps(durations))
    asked: list[list[str]] = []

    def collected(runner: object, entries: list[str], workers: int) -> list[str]:
        asked.append(entries)
        return [f"{files[0]}::test_one", f"{files[0]}::test_two"]

    monkeypatch.setattr(selection, "collect_test_ids", collected)
    entries = selection.split_entries(tmp_path, None, files, 4)
    assert asked == [[files[0]]]
    assert entries == [f"{files[0]}::test_one", f"{files[0]}::test_two", files[1], files[2]]
    parts = selection.split_files(tmp_path, entries, 2)
    assert sorted(entry for part in parts for entry in part) == entries
    asked.clear()
    assert selection.split_entries(tmp_path, None, files[1:], 4) == files[1:]
    assert asked == []


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
def test_a_test_without_a_recorded_time_weighs_the_recorded_mean(tmp_path: Path) -> None:
    from scripts.ci_mutation import selection

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_new.py").write_text("def test_one(): pass\n\n\nasync def test_two(): pass\n")
    (tmp_path / "tests/test_empty.py").write_text("VALUE = 1\n")
    durations = {"tests/test_known.py::test_a[1]": 2.0, "tests/test_known.py::test_a[2]": 4.0}
    expected = {
        "tests/test_known.py": 6.01,
        "tests/test_known.py::test_a": 6.01,
        "tests/test_known.py::test_a[1]": 2.01,
        "tests/test_known.py::test_later": 3.0,
        "tests/test_new.py": 12.0,
        "tests/test_new.py::test_one": 3.0,
        "tests/test_empty.py": 0.01,
    }
    assert selection.estimated_seconds(tmp_path, durations, list(expected)) == pytest.approx(expected)


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
def test_the_ids_of_a_heavy_file_without_a_recorded_time_spread_over_the_parts(tmp_path: Path) -> None:
    from scripts.ci_mutation import selection

    ids = [f"tests/test_new.py::test_{number}" for number in range(4)]
    (tmp_path / ".test_durations").write_text(json.dumps({"tests/test_known.py::test_a": 10.0}))
    parts = selection.split_files(tmp_path, ["tests/test_known.py", *ids], 5)
    assert sorted(len(part) for part in parts) == [1, 1, 1, 1, 1]


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
def test_the_statistics_copy_holds_one_mutant_for_each_function_a_shard_mutates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mutmut.configuration import Config

    from scripts.ci_mutation.selection import selected_mutants

    monkeypatch.setattr(
        Config, "get", lambda: SimpleNamespace(do_not_mutate_patterns=[], source_paths=[], max_stack_depth=-1)
    )
    source = (
        "def f(a, b):\n    return a - b + 1 if a < b else a * 2\n\n\n"
        "class Kept:\n    @staticmethod\n    def g(a):\n        return a + 1 if a > 2 else a - 3\n\n\n"
        "def untouched(a):\n    return a + 4\n"
    )
    changed = {2, 8}
    every_code, every = selected_mutants("scripts/sample.py", source, changed)
    code, names = selected_mutants("scripts/sample.py", source, changed, single=True)
    functions = [name.split("__mutmut_")[0] for name in names]
    assert len(functions) == len(set(functions)) == 2
    assert set(functions) == {name.split("__mutmut_")[0] for name in every}
    assert len(every) > 6
    assert len(code) < len(every_code)
    compile(code, "scripts/sample.py", "exec")
    assert code.count("def untouched(") == 1


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
@pytest.mark.parametrize("line", [2, 3, 4])
def test_a_function_changed_away_from_its_first_mutant_still_records_its_tests(
    monkeypatch: pytest.MonkeyPatch, line: int
) -> None:
    from mutmut.configuration import Config

    from scripts.ci_mutation.selection import mutation_counts, selected_mutant_names, selected_mutants

    monkeypatch.setattr(
        Config, "get", lambda: SimpleNamespace(do_not_mutate_patterns=[], source_paths=[], max_stack_depth=-1)
    )
    source = "def f(a, b):\n    c = a - b\n    d = c * 2\n    return d + 1\n"
    changed = {line}
    _, every = selected_mutants("scripts/sample.py", source, changed)
    code, names = selected_mutants("scripts/sample.py", source, changed, single=True)
    assert len(names) == 1
    assert names[0].split("__mutmut_")[0] == every[0].split("__mutmut_")[0]
    assert "@_mutmut_mutated(" in code
    assert len(every) == mutation_counts("scripts/sample.py", source, changed)[0]
    assert [name.rpartition(".")[2] for name in every] == selected_mutant_names("scripts/sample.py", source, changed)


@pytest.mark.feature("mutation-stats-round-fits-its-budget")
@pytest.mark.parametrize("limit, kept", [(-1.0, 0), (60.0, 2)])
def test_a_cache_save_past_its_limit_keeps_every_collected_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: float, kept: int
) -> None:
    from scripts.ci_mutation import stats_cache

    root, cache = tmp_path / "repo", tmp_path / "cache"
    (root / "tests").mkdir(parents=True)
    files = ["tests/test_a.py", "tests/test_b.py"]
    for path in files:
        (root / path).write_text("def test_one(): pass\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    fresh = {"status": 0, "tests": {}, "durations": {f"{path}::test_one": 1.0 for path in files}, "cpu": 2.0}
    monkeypatch.setattr(stats_cache, "SAVE_SECONDS", limit)
    results = stats_cache.collect_cached_stats(root, cache, {}, files, [], lambda chosen: [fresh])
    assert results == [fresh]
    assert len(list(cache.glob("*.index"))) == kept
    assert ("save stopped at" in capsys.readouterr().out) is (kept == 0)
