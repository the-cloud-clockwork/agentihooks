"""The mutation statistics round runs its shared tests to the end: a test fails there only for what it checks, never
for the Docker-less batch runner or for reading the trampolined copies mutmut writes under mutants/."""

import subprocess
from pathlib import Path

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
