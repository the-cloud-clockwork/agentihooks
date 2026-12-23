"""The short run's selection base and the gate's base and start."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_gate_dispatch as gate

REPOSITORY = "o/r"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    made: list[str] = []
    for number in range(4):
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", str(number))
        made.append(_git(tmp_path, "rev-parse", "HEAD"))
    monkeypatch.chdir(tmp_path)
    return made


def _answers(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[str]:
    asked: list[str] = []

    def api(path: str) -> Any:
        asked.append(path)
        return answer

    monkeypatch.setattr(gate, "_api", api)
    return asked


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_covers_a_push_whose_waiting_run_was_replaced(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _answers(monkeypatch, {"workflow_runs": [{"head_sha": commits[1]}, {"head_sha": commits[0]}]})
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[1]
    assert asked == ["repos/o/r/actions/workflows/dev-push.yml/runs?branch=dev&event=push&status=success&per_page=20"]


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_skips_the_head_itself_and_commits_outside_its_history(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, {"workflow_runs": [{"head_sha": commits[3]}, {"head_sha": "f" * 40}]})
    assert gate.selection_base(REPOSITORY, commits[2], commits[3]) == commits[2]
    assert gate.selection_base(REPOSITORY, "0" * 40, commits[3]) == f"{commits[3]}^"


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_the_gate_starts_on_dev_from_the_revision_main_carries(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[tuple[str, ...]] = []
    message = f"Promote green dev to main\n\nGraded dev revision: {commits[1]}\n\nTests: https://example.com"
    _answers(monkeypatch, {"commit": {"message": message}})
    monkeypatch.setattr(gate, "_run", lambda *command: ran.append(command) or "")
    assert gate.start(REPOSITORY, commits[3]) == f"Started the gate on dev for everything since {commits[1]}"
    command = ("gh", "workflow", "run", "test.yml", "--repo", REPOSITORY, "--ref", "dev")
    assert ran == [(*command, "-f", "gate_plant=true", "-f", f"base={commits[1]}")]


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_a_promoted_head_starts_no_gate_and_an_unusable_base_fails(
    commits: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "_run", lambda *command: pytest.fail(f"started {command}"))
    _answers(monkeypatch, {"commit": {"message": f"Graded dev revision: {commits[3]}"}})
    assert gate.start(REPOSITORY, commits[3]) == f"{commits[3]} is already promoted; no gate run is due"
    _answers(monkeypatch, {"commit": {"message": f"Graded dev revision: {'f' * 40}"}})
    with pytest.raises(SystemExit, match="is not in the history of"):
        gate.start(REPOSITORY, commits[3])
    _answers(monkeypatch, {"commit": {"message": "a hand written commit"}})
    with pytest.raises(SystemExit, match="main names no graded dev revision"):
        gate.start(REPOSITORY, commits[3])
