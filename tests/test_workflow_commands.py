import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.workflow_commands import carrying_commands, refuse_commands

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]

COMMANDS = [
    "error",
    "warning",
    "notice",
    "debug",
    "group",
    "endgroup",
    "add-mask",
    "stop-commands",
    "echo",
    "set-output",
    "save-state",
    "add-path",
    "set-env",
    "add-matcher",
    "remove-matcher",
]


def test_a_node_id_carrying_the_error_command_fails_collection():
    nodeid = 'tests/test_x.py::test_y[echo "::error::boom"]'
    with pytest.raises(pytest.UsageError, match="1 test node ids carry a GitHub workflow command") as raised:
        refuse_commands(["tests/test_x.py::test_plain", nodeid])
    assert nodeid in str(raised.value)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("ending", [" file=a.py", "::"], ids=["with_parameters", "bare"])
def test_every_command_form_is_found(command, ending):
    assert carrying_commands([f"tests/test_x.py::test_y[::{command}{ending}]"]) != []


def test_ordinary_node_ids_pass():
    nodeids = [
        "tests/test_x.py::test_error_is_reported",
        "tests/test_x.py::TestGroup::test_warning",
        "tests/test_x.py::errors::test_y",
        "tests/test_x.py::test_y[error]",
    ]
    assert carrying_commands(nodeids) == []
    refuse_commands(nodeids)


PROBES = """
import pytest


@pytest.mark.parametrize("text", ["::error title=x::boom", "plain"])
def test_text(text):
    pass


def test_beside():
    pass
"""


@pytest.mark.feature("workflow-command-id-one-red-case")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_refused_test_id_is_one_red_case_and_the_others_finish(tmp_path: Path, workers: str) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / ".test_durations").write_text("{}")
    (tmp_path / "test_probes.py").write_text(PROBES)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_"))
    }
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "tests.flake_ledger", "test_probes.py"]
        + ["-v", "-n", workers, "--dist", "loadgroup"],
        cwd=tmp_path,
        env={**env, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=50,
    )
    output = ran.stdout + ran.stderr
    assert "INTERNALERROR" not in output, output
    assert ran.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "1 failed, 2 passed" in output
    assert "FAILED test_probes.py::test_text[__error title=x::boom]" in output
    assert "::error" not in output


@pytest.mark.parametrize("value", ["x" * 118_000, b" " * 1_048_576, "y" * 118_000])
def test_a_value_too_long_for_one_line_of_the_job_log_gets_a_short_id(
    request: pytest.FixtureRequest, value: str | bytes
) -> None:
    assert len(value) >= 118_000
    assert len(request.node.nodeid) < 200


@pytest.mark.parametrize("value", ["z" * 1_000])
def test_a_value_that_fits_a_line_stays_its_own_id(request: pytest.FixtureRequest, value: str) -> None:
    assert f"[{value}]" in request.node.nodeid
