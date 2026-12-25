"""The fresh session check of the CI lab scheduler's start reads the live pod and says when it cannot."""

import json
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import fresh_proof, lab_start_check

CHECK = "lab-scheduler-first-start"
Answer = Callable[..., Any]


def pod(restarts: int = 0, ready: str = "2026-12-24T21:03:58Z", state: str = "running") -> dict[str, Any]:
    return {
        "status": {
            "containerStatuses": [{"restartCount": restarts, "state": {state: {"startedAt": "2026-12-24T21:03:45Z"}}}],
            "conditions": [
                {"type": "PodScheduled", "status": "True", "lastTransitionTime": "2026-12-24T21:03:41Z"},
                {"type": "Ready", "status": "True" if ready else "False", "lastTransitionTime": ready},
            ],
        }
    }


def kubectl(*pods: dict[str, Any], code: int = 0, error: str = "") -> Answer:
    def run(command: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, code, json.dumps({"items": pods}), error)

    return run


@pytest.mark.feature("lab-scheduler-first-start-check")
@pytest.mark.parametrize(
    ("live", "passes"),
    [
        (pod(), True),
        (pod(ready="2026-12-24T21:04:44Z"), True),
        (pod(ready="2026-12-24T21:04:45Z"), False),
        (pod(ready="2026-12-24T21:03:44Z"), False),
        (pod(restarts=1), False),
        (pod(ready=""), False),
        (pod(state="waiting"), False),
    ],
    ids=["first-try", "59-seconds", "60-seconds", "before-start", "restarted", "not-ready", "not-running"],
)
def test_the_check_needs_no_restart_and_a_ready_scheduler_within_a_minute_of_its_start(
    monkeypatch: pytest.MonkeyPatch, live: dict[str, Any], passes: bool
) -> None:
    monkeypatch.setattr(subprocess, "run", kubectl(live))
    assert fresh_proof.CHECKS[CHECK]() is passes


@pytest.mark.feature("lab-scheduler-first-start-check")
def test_the_check_only_reads_the_scheduler_pods_of_the_lab(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    answer = kubectl(pod())

    def run(command: list[str], **options: Any) -> Any:
        asked.append(command)
        assert options["timeout"] == 5
        return answer(command, **options)

    monkeypatch.setattr(subprocess, "run", run)
    fresh_proof.CHECKS[CHECK]()
    [command] = asked
    assert command[:5] == ["kubectl", "-n", "ci-lab", "get", "pods"]
    assert "app.kubernetes.io/component=scheduler" in command


def absent(*_command: Any, **_options: Any) -> Any:
    raise FileNotFoundError("kubectl")


def silent(*_command: Any, **_options: Any) -> Any:
    raise subprocess.TimeoutExpired("kubectl", 5)


@pytest.mark.feature("lab-scheduler-first-start-check")
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (kubectl(code=1, error="a login plugin printed this"), "no cluster login reads the lab: kubectl exited 1$"),
        (absent, "FileNotFoundError"),
        (silent, "TimeoutExpired"),
        (kubectl(), "no lab scheduler"),
    ],
    ids=["no-login", "no-kubectl", "no-answer", "no-pod"],
)
def test_a_machine_that_cannot_see_the_lab_says_it_cannot_tell(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, reason: str
) -> None:
    monkeypatch.setattr(subprocess, "run", answer)
    with pytest.raises(lab_start_check.CannotTell, match=reason):
        fresh_proof.CHECKS[CHECK]()
