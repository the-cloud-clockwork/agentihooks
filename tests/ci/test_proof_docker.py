from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

from scripts import ci_proof_legs as proof
from scripts.ci_mutation import browser

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def selections(tmp_path: Path) -> Path:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_plain.py").write_text('def test_plain():\n    assert ["docker", "run"]\n')
    (tests / "test_marked.py").write_text(
        "import pytest\npytestmark = [pytest.mark.docker]\ndef test_container(): pass\n"
    )
    (tests / "test_mixed.py").write_text(
        "import pytest\ndef test_plain(): pass\n"
        "@pytest.mark.docker\ndef test_container(): pass\n"
        "@pytest.mark.docker\nclass TestContainer:\n    def test_runs(self): pass\n"
    )
    (tests / "test_class.py").write_text(
        "import pytest\nclass TestContainer:\n    pytestmark = pytest.mark.docker\n    def test_runs(self): pass\n"
    )
    return tmp_path


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (["tests/test_plain.py"], []),
        (["tests/test_marked.py"], ["tests/test_marked.py"]),
        (["tests/test_mixed.py::test_plain"], []),
        (["tests/test_mixed.py::test_container[case]"], ["tests/test_mixed.py::test_container[case]"]),
        (["tests/test_mixed.py::TestContainer::test_runs"], ["tests/test_mixed.py::TestContainer::test_runs"]),
        (["tests/test_plain.py", "tests/test_marked.py"], ["tests/test_marked.py"]),
        (["tests/test_class.py"], ["tests/test_class.py"]),
        (["tests/test_class.py::TestContainer"], ["tests/test_class.py::TestContainer"]),
        (["tests/test_class.py::TestContainer::test_runs"], ["tests/test_class.py::TestContainer::test_runs"]),
        (["tests/"], ["tests/test_class.py", "tests/test_marked.py", "tests/test_mixed.py"]),
    ],
)
@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_only_marked_selections_need_the_docker_proof(
    selections: Path, requested: list[str], expected: list[str]
) -> None:
    assert proof.docker_tests(selections, requested) == expected


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_marks_in_strings_do_not_require_docker(selections: Path) -> None:
    (selections / "tests/test_text.py").write_text('text = "pytestmark = pytest.mark.docker"\n')
    assert proof.docker_tests(selections, ["tests/test_text.py"]) == []


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_mutation_and_focused_proofs_share_mark_reading(selections: Path) -> None:
    assert browser.needs_docker(selections, ["tests/test_marked.py"])
    assert browser.needs_docker(selections, ["tests/test_class.py"])


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_refusal_names_only_docker_tests_and_prints_a_ready_command(
    selections: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(selections)
    monkeypatch.setenv("TEST_PATHS", "tests/test_plain.py tests/test_marked.py")
    monkeypatch.setenv("GITHUB_REF_NAME", "branch-with-'quote")
    assert proof.main(["docker"]) == 1
    output = capsys.readouterr().out
    assert "::error::" in output
    assert "tests/test_marked.py" in output
    assert "tests/test_plain.py" not in output
    command = next(line for line in output.splitlines() if line.startswith("gh workflow run"))
    assert shlex.split(command) == [
        "gh",
        "workflow",
        "run",
        "proofs.yml",
        "--ref",
        "branch-with-'quote",
        "-f",
        "proof=tests-docker",
        "-f",
        "tests=tests/test_marked.py",
    ]


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_plain_tests_pass_the_docker_check(
    selections: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(selections)
    monkeypatch.setenv("TEST_PATHS", "tests/test_plain.py")
    assert proof.main(["docker"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_plan_refuses_before_reading_durations_or_writing_a_matrix(
    selections: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(selections)
    monkeypatch.setenv("TEST_PATHS", "tests/test_plain.py tests/test_marked.py")
    monkeypatch.setenv("PROOF_KIND", "tests")
    output = selections / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert proof.main(["plan"]) == 1
    assert not output.exists()


@pytest.mark.parametrize("kind", ["tests-docker", "coverage-loss", ""])
@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_other_plans_keep_docker_tests(selections: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    monkeypatch.chdir(selections)
    monkeypatch.setenv("TEST_PATHS", "tests/test_marked.py")
    monkeypatch.setenv("PROOF_KIND", kind)
    durations = selections / "durations"
    durations.write_text("{}")
    monkeypatch.setattr(proof, "DURATIONS", str(durations))
    output = selections / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert proof.main(["plan"]) == 0
    assert "tests/test_marked.py" in output.read_text()


@pytest.mark.feature("focused-tests-refuse-docker-before-install")
def test_focused_refusal_precedes_install_and_only_gates_the_tests_proof() -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    guard = next(step for step in steps if step.get("run") == "python -m scripts.ci_proof_legs docker")
    assert guard["if"] == "github.event.inputs.proof == 'tests'"
    assert steps.index(guard) < next(index for index, step in enumerate(steps) if step.get("name") == "Set up uv")
    plan = yaml.safe_load((ROOT / ".github/jobs/proofs/tests-plan/action.yml").read_text())
    split = next(step for step in plan["runs"]["steps"] if step.get("id") == "plan")
    assert split["env"]["PROOF_KIND"] == "${{ github.event.inputs.proof }}"
