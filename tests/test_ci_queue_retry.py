import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_queue_retry

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/queue_retry"
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
SHUTDOWN = (FIXTURES / "shutdown_signal.txt").read_text()
LOST = (FIXTURES / "lost_communication.txt").read_text()
RED = (FIXTURES / "test_failure.txt").read_text()
QUOTED_LOSS = (FIXTURES / "failure_quoting_a_loss.txt").read_text()


def shard_api(annotations: list[str], log: str | None) -> Callable[..., str]:
    def api(path: str, *flags: str) -> str:
        if path == "repos/o/r/check-runs/1/annotations":
            return json.dumps([{"message": note} for note in annotations])
        assert path == "repos/o/r/actions/jobs/1/logs"
        assert flags == ("--allow-escape-sequences",)
        if log is None:
            raise subprocess.CalledProcessError(1, ["gh", "api", path])
        return log

    return api


@pytest.mark.parametrize(
    ("text", "lost"), [(SHUTDOWN, True), (LOST, True), (RED, False)], ids=["shutdown", "communication", "red-tests"]
)
def test_a_recorded_runner_loss_is_told_from_a_test_failure(text: str, lost: bool) -> None:
    assert ci_queue_retry.runner_lost(text) is lost


def test_judges_are_the_jobs_that_wait_on_the_unit_shards() -> None:
    downstream = ci_queue_retry.dependents(WORKFLOW)
    assert {"shard-check", "Gate — Required"} <= downstream
    assert not {"unit", "lint", "durations", "split", "test-count"} & downstream


def test_a_signature_quoted_in_test_output_is_not_a_runner_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    quoted = "E   AssertionError: 'The runner has received a shutdown signal' != ''\n##[error]Process completed with exit code 1."
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api([], quoted))
    text = ci_queue_retry.job_text("o/r", 1, True)
    assert text == "##[error]Process completed with exit code 1."
    assert not ci_queue_retry.runner_lost(text)


def test_a_shard_whose_tests_reported_failures_is_not_lost_whatever_its_output_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quoted = "Process completed with exit code 1.\\n##[error]The runner has received a shutdown signal.-True]"
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api([quoted, "Process completed with exit code 1."], QUOTED_LOSS))
    assert not ci_queue_retry.runner_lost(ci_queue_retry.job_text("o/r", 1, True))


def test_colour_codes_in_the_shard_log_keep_the_runner_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    coloured = "\x1b[36;1mpytest -n auto\x1b[0m\n" + SHUTDOWN.replace("##[error]", "\x1b[31m##[error]") + "\x1b[0m"
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api([], coloured))
    assert ci_queue_retry.runner_lost(ci_queue_retry.job_text("o/r", 1, True))


def test_an_unreadable_shard_log_is_a_runner_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api([], None))
    text = ci_queue_retry.job_text("o/r", 1, True)
    assert text == "The job log could not be read"
    assert ci_queue_retry.runner_lost(text)


def test_an_unreadable_log_beside_a_step_exit_is_not_a_runner_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api(["Process completed with exit code 1."], None))
    text = ci_queue_retry.job_text("o/r", 1, True)
    assert text == "Process completed with exit code 1."
    assert not ci_queue_retry.runner_lost(text)


@pytest.mark.parametrize("unreadable", [False, True])
@pytest.mark.parametrize("loss", ["", "The runner has received a shutdown signal."], ids=["no-loss", "runner-shutdown"])
def test_a_step_timeout_is_not_retried_even_with_a_loss_signature(
    monkeypatch: pytest.MonkeyPatch, unreadable: bool, loss: str
) -> None:
    timeout = "The action 'Run tests' has timed out after 12 minutes."
    log = None if unreadable else f"##[error]{timeout}\n##[error]{loss}"
    monkeypatch.setattr(ci_queue_retry, "_api", shard_api([timeout, loss], log))
    assert not ci_queue_retry.runner_lost(ci_queue_retry.job_text("o/r", 1, True))


def test_judges_follow_needs_through_every_level() -> None:
    workflow: dict[Any, Any] = {
        "jobs": {
            "b": {"needs": ["a"]},
            "a": {"needs": "unit", "name": "A"},
            "unit": {},
            "lint": {},
            "c": {"needs": ["lint"]},
        }
    }
    assert ci_queue_retry.dependents(workflow) == {"A", "b"}


def test_gh_api_runs_checked_with_text_output(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, options))
        return subprocess.CompletedProcess(argv, 0, stdout="answer")

    monkeypatch.setattr(ci_queue_retry.subprocess, "run", run)
    assert ci_queue_retry._api("repos/o/r", "-f", "x=1") == "answer"
    assert calls == [
        (["gh", "api", "repos/o/r", "-f", "x=1"], {"capture_output": True, "check": True, "timeout": 120, "text": True})
    ]
