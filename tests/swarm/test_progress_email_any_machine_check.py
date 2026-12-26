"""The fresh session check that the installed email timer text works in a home folder of any name."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import progress_email_any_machine
from scripts.swarm import fresh_proof, seat_crons
from tests.swarm.test_fresh_checks import progress_email_bundle

pytestmark = pytest.mark.unit

CHECK = "progress-email-check-any-machine"
SCRIPT = """#!/usr/bin/env bash
set -euo pipefail
[[ "$(agentihooks seat show)" == "slave@${AGENTIHOOKS_SWARM}" ]] || { echo no; exit 0; }
agentihooks progress-email due "$1"
"""


PROMPT = next(cron.prompt for cron in seat_crons.CRONS if cron.name == "progress-email")


def with_due_check(state: dict[str, Any], script: str = SCRIPT, prompt: str = PROMPT) -> dict[str, Any]:
    """Give the made up bundle of the state an email skill whose due check is the script and whose activation gives the
    timer the prompt."""
    folder = Path(state["bundle"]["path"]) / "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
    (folder / "due_check.sh").write_text(script)
    (folder / "activate.py").write_text(f"PROMPT = {prompt!r}\n")
    return state


@pytest.mark.feature("progress-email-check-any-machine")
@pytest.mark.parametrize(
    ("kept", "broken", "expected"),
    [("", "", True), ('due "$1"', 'due "$HOME"', False), ("set -euo", "exit 1; set -euo", False)],
    ids=["answers", "asks for a folder", "ends in an error"],
)
def test_the_check_passes_only_when_the_loaded_due_check_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str, broken: str, expected: bool
) -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_any_machine.holds
    state = with_due_check(progress_email_bundle(tmp_path / "bundle"), SCRIPT.replace(kept, broken) if kept else SCRIPT)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert fresh_proof.CHECKS[CHECK]() is expected


@pytest.mark.feature("progress-email-check-any-machine")
@pytest.mark.parametrize("text", ["run `bash /home/iamroot/due_check.sh repo`", "run due_check.sh"])
def test_the_check_fails_once_the_timer_runs_another_file_or_no_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    state = with_due_check(progress_email_bundle(tmp_path / "bundle"), prompt=text)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    crons = [replace(cron, prompt=text) if cron.name == "progress-email" else cron for cron in seat_crons.CRONS]
    monkeypatch.setattr(seat_crons, "CRONS", tuple(crons))
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("progress-email-check-any-machine")
def test_the_check_fails_once_the_skill_gives_the_timer_another_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = with_due_check(progress_email_bundle(tmp_path / "bundle"), prompt=PROMPT + " ")
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("progress-email-check-any-machine")
def test_the_check_fails_without_a_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    assert not fresh_proof.CHECKS[CHECK]()
