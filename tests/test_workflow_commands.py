import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_test_ids import COMMAND, plain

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


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("ending", [" file=a.py", "::"], ids=["with_parameters", "bare"])
def test_every_command_form_is_found(command: str, ending: str) -> None:
    nodeid = f"tests/test_x.py::test_y[:::{command}{ending}]"
    assert COMMAND.search(nodeid)
    assert plain(nodeid) == f"tests/test_x.py::test_y[:__{command}{ending}]"
    assert not COMMAND.search(plain(nodeid))


def test_ordinary_node_ids_pass():
    nodeids = [
        "tests/test_x.py::test_error_is_reported",
        "tests/test_x.py::TestGroup::test_warning",
        "tests/test_x.py::errors::test_y",
        "tests/test_x.py::test_y[error]",
    ]
    assert [plain(nodeid) for nodeid in nodeids] == nodeids


PROBES = """
import pytest


@pytest.mark.parametrize("text", ["::error title=x::boom", "plain"])
def test_text(text):
    pass


def test_beside():
    pass
"""


def _nested(tmp_path: Path, workers: str, *extra: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / ".test_durations").write_text("{}")
    (tmp_path / "test_probes.py").write_text(PROBES)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_"))
    }
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "tests.flake_ledger", "test_probes.py"]
        + ["-v", "-n", workers, "--dist", "loadgroup", *extra],
        cwd=tmp_path,
        env={**env, "PYTHONPATH": f"{ROOT}{os.pathsep}{tmp_path}"},
        capture_output=True,
        text=True,
        timeout=50,
    )


@pytest.mark.feature("workflow-command-id-one-red-case")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_refused_test_id_is_one_red_case_and_the_others_finish(tmp_path: Path, workers: str) -> None:
    ran = _nested(tmp_path, workers)
    output = ran.stdout + ran.stderr
    assert "INTERNALERROR" not in output, output
    assert ran.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "1 failed, 2 passed" in output
    assert "FAILED test_probes.py::test_text[__error title=x::boom]" in output
    assert "::error" not in output


@pytest.mark.feature("collection-usage-error-names-itself")
@pytest.mark.parametrize("workers,code", [("0", pytest.ExitCode.USAGE_ERROR), ("2", pytest.ExitCode.INTERRUPTED)])
def test_a_usage_error_during_collection_is_printed_and_blames_no_test(
    tmp_path: Path, workers: str, code: pytest.ExitCode
) -> None:
    (tmp_path / "refusing.py").write_text(
        "import pytest\n"
        "def pytest_collection_modifyitems(items):\n"
        "    raise pytest.UsageError('::error::the planted refusal')\n"
    )
    ran = _nested(tmp_path, workers, "-p", "refusing")
    output = ran.stdout + ran.stderr
    assert "__error::the planted refusal" in output, output
    assert "::error" not in output
    assert "INTERNALERROR" not in output
    assert "test_probes.py::" not in output
    assert ran.returncode == code


@pytest.mark.parametrize("value", ["x" * 118_000, b" " * 1_048_576, "y" * 118_000])
def test_a_value_too_long_for_one_line_of_the_job_log_gets_a_short_id(
    request: pytest.FixtureRequest, value: str | bytes
) -> None:
    assert len(value) >= 118_000
    assert len(request.node.nodeid) < 200


@pytest.mark.parametrize("value", ["z" * 1_000])
def test_a_value_that_fits_a_line_stays_its_own_id(request: pytest.FixtureRequest, value: str) -> None:
    assert f"[{value}]" in request.node.nodeid
