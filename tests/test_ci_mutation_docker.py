import json
from pathlib import Path

import pytest

from scripts.ci_mutation import plan
from scripts.ci_mutation.browser import needs_browser, needs_docker

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("mutation-docker-runner")
def test_the_ledger_compose_tls_tests_need_docker() -> None:
    assert needs_docker(ROOT, ["tests/test_ledger_compose_tls.py"]) is True


@pytest.mark.feature("mutation-docker-runner")
def test_a_plain_test_needs_no_docker(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_plain.py").write_text(
        'import subprocess\nsubprocess.run(["git", "docker"])\nNAME = "docker"\nARGS = ("compose", "docker")\n'
    )
    assert needs_docker(tmp_path, ["tests/test_plain.py"]) is False


@pytest.mark.feature("mutation-docker-runner")
@pytest.mark.parametrize(
    "files",
    [
        {"tests/test_stack.py": 'import subprocess\nsubprocess.run(["docker", "compose", "up"])\n'},
        {"tests/test_stack.py": 'COMMAND = ("docker", "ps")\n'},
        {"tests/test_stack.py": "import tests.stack\n", "tests/stack.py": 'COMMAND = ["docker", "ps"]\n'},
        {"tests/stack/test_up.py": "", "tests/stack/conftest.py": 'COMMAND = ["docker", "ps"]\n'},
    ],
    ids=["list", "tuple", "helper", "conftest"],
)
def test_docker_commands_are_found_through_helpers_and_fixtures(tmp_path: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    test = next(name for name in files if Path(name).name.startswith("test_"))
    assert needs_docker(tmp_path, [test]) is True
    assert needs_browser(tmp_path, [test]) is False


@pytest.mark.feature("mutation-docker-runner")
def test_the_plan_reports_docker_for_selected_docker_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_stack.py").write_text('COMMAND = ["docker", "ps"]\n')
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["plan", "--base", "base"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/stack.py": {1}})
    monkeypatch.setattr(plan, "estimate", lambda *args, **kwargs: (10.0, 1, ["tests/test_stack.py::test_up"]))
    monkeypatch.setattr(plan, "validate_tests", lambda *args: None)
    monkeypatch.setattr(plan, "first_tests", lambda *args: {})
    monkeypatch.setattr(plan, "stats_part_count", lambda *args: (1, 10.0))
    assert plan.main() == 0
    lines = output.read_text().splitlines()
    assert "browser=false" in lines
    assert "docker=true" in lines
    assert json.loads((tmp_path / ".mutation-plan.json").read_text())["stats_parts"] == 1
