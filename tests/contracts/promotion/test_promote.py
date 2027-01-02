import re
import subprocess
from pathlib import Path

import pytest


@pytest.mark.feature("promotion-red-graded-job-fails-at-once")
def test_promotion_api_contracts() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-name-pattern=^(?!promotion (?:create|merge)|a promotion merge retry)",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.feature("promotion-writes-recover-server-errors")
def test_promotion_server_error_contracts() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-name-pattern=promotion (create|merge)|a promotion merge retry",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.feature("promotion-current-job-not-completed")
def test_the_release_waits_for_the_job_that_started_it() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            "--test-name-pattern=^holds the release until the job that started it ended",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^# pass 4$", result.stdout, re.MULTILINE), result.stdout


@pytest.mark.feature("release-run-of-its-own")
def test_a_release_proves_the_gate_run_it_is_given() -> None:
    names = "^(refuses a gate run |refuses a release |compares the workflow files with the commit)"
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            f"--test-name-pattern={names}",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^# pass 12$", result.stdout, re.MULTILINE), result.stdout


@pytest.mark.feature("promotion-changing-grade-poll-diagnostics")
def test_changed_promotion_grade_polls_are_logged() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            "--test-name-pattern=^logs ",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^# pass 2$", result.stdout, re.MULTILINE), result.stdout


@pytest.mark.feature("promotion-unstable-snapshot-ignores-dev-commit")
def test_unstable_snapshot_merges_without_reading_the_dev_commit() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            "--test-name-pattern=^an unstable snapshot merges ",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^# pass 4$", result.stdout, re.MULTILINE), result.stdout


@pytest.mark.feature("promotion-gate-one-producer")
def test_promotion_waits_for_the_required_gate_the_lab_posts() -> None:
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            "--test-name-pattern=^the lab gate ",
            str(Path(__file__).with_name("promote.cjs")),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^# pass 23$", result.stdout, re.MULTILINE), result.stdout
