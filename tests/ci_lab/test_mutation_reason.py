"""A failed mutation unit's report names how its run ended and the last lines of its output, and no environment value."""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import executors, sandbox
from scripts.ci_lab.outcomes import FAILED, PASSED
from scripts.ci_lab.sandbox import Outcome
from scripts.ci_lab.worker import Finished
from tests.ci_lab import test_executors
from tests.ci_lab.test_executors import (
    CACHED_WITH_GRADER,
    MUTANTS,
    REACHING,
    Box,
    FakeWorktrees,
    folder,
    lease,
    mutation_settings,
    pod_of,
    python_in,
    report,
)

bwrap = test_executors.bwrap
mutation_tree = test_executors.mutation_tree
trampolines = test_executors.trampolines
venv = test_executors.venv

FAILS_IN_ITS_START = "import absent_runner_part\n"
RUNS_THE_TESTS = """import json
import sys
from pathlib import Path

import pytest

tree = json.loads(Path(sys.argv[1]).read_text())["tree"]
sys.exit(int(pytest.main(["-q", "-p", "no:cacheprovider", "--rootdir", tree, f"{tree}/tests/test_alpha.py"])))
"""
SHOWS_ITS_ENVIRONMENT = """import os


def test_a():
    print(dict(os.environ))
    for name, value in os.environ.items():
        print(f"{name}={value}")
    print("the zone is", os.environ["TZ"], "today")
    raise AssertionError("shown")
"""
UNITS = [("stats", ("tests/test_alpha.py",)), ("mutant", MUTANTS)]


class Speaking(Box):
    """A sandbox whose every run leaves the same output."""

    output = ""

    def run(self, argv: list[str], timeout: float) -> Outcome:
        outcome = super().run(argv, timeout)
        outcome.log.write_text(self.output)
        return outcome


def ran_by(
    tmp_path: Path, tree: Path, runner: str, kind: str, members: tuple[str, ...]
) -> tuple[Finished, dict[str, Any]]:
    """Return a unit graded by a process of the given runner, with its report."""
    python_in(tmp_path / "venv")
    files = {"scripts/__init__.py": "", "scripts/ci_lab/__init__.py": "", "scripts/ci_lab/run_mutation.py": runner}
    pod = pod_of(tmp_path, FakeWorktrees({"h1": tree, "g1": folder(tmp_path, "grader", files)}))
    unit = lease(kind, "k1", members, manifest='["tests/test_alpha.py"]')
    finished = executors.mutation(pod, mutation_settings(tmp_path), unit, pod.runs)
    return finished, report(finished, pod)


def answered_by(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tree: Path, box: Speaking, kind: str = "mutant"
) -> tuple[str, dict[str, Any]]:
    """Return the outcome and report of a unit whose sandbox runs box scripts."""
    monkeypatch.setattr(executors, "Sandbox", box)
    pod = pod_of(tmp_path, FakeWorktrees({"h1": tree, "g1": tmp_path / "grader"}))
    unit = lease(kind, "k1", dict(UNITS)[kind], manifest='["tests/test_alpha.py"]')
    finished = executors.mutation(pod, mutation_settings(tmp_path), unit, pod.runs)
    return finished.outcome, report(finished, pod)


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.parametrize(("kind", "members"), UNITS)
@pytest.mark.usefixtures("bwrap", "trampolines", "venv")
def test_a_unit_that_fails_in_its_start_names_its_exit_code_and_error(
    tmp_path: Path, mutation_tree: Path, kind: str, members: tuple[str, ...]
) -> None:
    finished, record = ran_by(tmp_path, mutation_tree, FAILS_IN_ITS_START, kind, members)

    assert finished.outcome == FAILED
    assert record["reason"].startswith("exit code 1\n")
    assert record["reason"].endswith("ModuleNotFoundError: No module named 'absent_runner_part'")


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.parametrize(("kind", "members"), UNITS)
@pytest.mark.usefixtures("bwrap", "trampolines", "venv")
def test_a_unit_whose_tests_fail_names_the_failed_test_and_its_error(
    tmp_path: Path, mutation_tree: Path, kind: str, members: tuple[str, ...]
) -> None:
    (mutation_tree / "tests/test_alpha.py").write_text("def test_a():\n    assert 4 == 1\n")

    finished, record = ran_by(tmp_path, mutation_tree, RUNS_THE_TESTS, kind, members)

    assert finished.outcome == FAILED
    assert record["reason"].startswith("exit code 1\n")
    assert "E       assert 4 == 1\n" in record["reason"]
    assert "test_alpha.py::test_a" in record["reason"]


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.usefixtures("bwrap", "trampolines", "venv")
def test_the_reason_holds_no_value_of_the_run_s_environment(tmp_path: Path, mutation_tree: Path) -> None:
    (mutation_tree / "tests/test_alpha.py").write_text(SHOWS_ITS_ENVIRONMENT)

    finished, record = ran_by(tmp_path, mutation_tree, RUNS_THE_TESTS, "stats", ("tests/test_alpha.py",))

    given = sandbox.environment(finished.log.parent, sandbox.PortRange(1, 10), {"PATH": ""}, tmp_path)
    shown = dict(re.findall(r"^(\w+)=(.*)$", finished.log.read_text(), re.MULTILINE))
    told = dict(re.findall(r"^(\w+)=(.*)$", record["reason"], re.MULTILINE))
    assert shown["HOME"] == given["HOME"]
    assert {name: told[name] for name in given} == dict.fromkeys(given, "***")
    for name in given:
        assert f"'{name}': '{shown[name]}'" not in record["reason"]
    assert "the zone is *** today" in record["reason"]
    assert f"{tmp_path / 'venv' / 'bin'}:/usr/local/bin:{os.defpath}" not in record["reason"]


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.usefixtures("trampolines", "venv")
def test_a_unit_stopped_at_its_time_limit_names_the_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation_tree: Path
) -> None:
    box = Speaking([(None, None)], tmp_path)
    box.output = "tests/test_alpha.py ."

    _, record = answered_by(monkeypatch, tmp_path, mutation_tree, box, "stats")

    assert record["reason"] == "stopped at its limit of 30 seconds\ntests/test_alpha.py ."


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.usefixtures("trampolines", "venv")
def test_a_unit_with_a_living_mutant_names_it_and_keeps_its_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation_tree: Path
) -> None:
    statuses = zip(MUTANTS, ("killed", "suspicious"), strict=True)
    graded = {"rows": [{"name": name, "status": status, "seconds": 0.1} for name, status in statuses]}
    box = Speaking([(0, {"stats": [REACHING]}), (0, graded)], tmp_path)
    box.output = "MemoryError\n"

    outcome, record = answered_by(monkeypatch, tmp_path, mutation_tree, box)

    assert (outcome, record["rows"]) == (FAILED, graded["rows"])
    assert record["reason"] == f"not killed: {MUTANTS[1]} suspicious\nMemoryError"


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.parametrize(
    ("output", "kept"),
    [
        ("y" * executors.REASON_TAIL + "\nlast\nlines\n", "last\nlines"),
        ("head\n" + "x" * executors.REASON_TAIL, "x" * executors.REASON_TAIL),
        ("x" * 2 * executors.REASON_TAIL, "x" * executors.REASON_TAIL),
    ],
    ids=["whole lines", "a cut between lines", "one long line"],
)
@pytest.mark.usefixtures("trampolines", "venv")
def test_the_reason_keeps_the_end_of_a_long_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation_tree: Path, output: str, kept: str
) -> None:
    box = Speaking([(2, None)], tmp_path)
    box.output = output

    _, record = answered_by(monkeypatch, tmp_path, mutation_tree, box, "stats")

    assert record["reason"] == f"exit code 2\n{kept}"


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
@pytest.mark.usefixtures("trampolines", "venv")
def test_a_passed_unit_s_report_stays_as_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation_tree: Path, kind: str
) -> None:
    graded = {"rows": [{"name": name, "status": "killed", "seconds": 0.1} for name in MUTANTS]}
    answers: dict[str, dict[str, Any]] = {"stats": {"stats": [REACHING]}, "mutant": graded}
    scripted: list[tuple[int | None, dict[str, Any] | None]] = [(0, answers["stats"]), (0, graded)]
    box = Speaking(scripted[: 1 if kind == "stats" else 2], tmp_path)
    box.output = json.dumps(graded)

    outcome, record = answered_by(monkeypatch, tmp_path, mutation_tree, box, kind)

    assert outcome == PASSED
    assert record == {**answers[kind], "seconds": 2.5, "caches": CACHED_WITH_GRADER}


@pytest.mark.feature("lab-failed-mutation-unit-reason")
@pytest.mark.parametrize("fault", ["", "reason lost", "value shown"])
def test_the_registered_check_fails_once_the_reason_is_lost_or_shows_a_value(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_failed_unit_reason
    from scripts.swarm import fresh_proof

    if fault == "reason lost":
        monkeypatch.setattr(executors, "_reason", lambda *_: "")
    if fault == "value shown":
        monkeypatch.setattr(executors, "_without_values", lambda text, _env: text)
    assert fresh_proof.CHECKS["lab-failed-unit-names-reason"] is lab_failed_unit_reason.named
    assert lab_failed_unit_reason.named() is not bool(fault)
