"""The fresh session check that the loaded email skill and the progress email command share one record."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import progress_email_store
from scripts.seat_brief import sources
from scripts.swarm import fresh_proof, progress_email
from tests.swarm.test_fresh_checks import progress_email_bundle

pytestmark = pytest.mark.unit

CHECK = "progress-email-shared-record"
SKILL = """
import json
import subprocess


def command(action, repo, given=None):
    argv = ["agentihooks", "progress-email", action, repo]
    done = subprocess.run(argv, input=json.dumps(given), capture_output=True, text=True, timeout=120)
    if done.returncode and done.stdout.strip() != "refused":
        raise SystemExit("failed")
    return done.stdout.strip() != "refused"


def acquire_lock(repo):
    return command("lock", repo)


def renew_lock(repo):
    return command("renew", repo)


def record_sent(repo, left, commits):
    command("sent", repo, {"left": left, "commits": commits})
"""


def with_email_skill(state: dict[str, Any], skill: str = SKILL) -> dict[str, Any]:
    """Give the made up bundle of the state an email skill that keeps its state as skill says."""
    folder = "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
    file = Path(state["bundle"]["path"]) / folder / "_state.py"
    file.write_text(file.read_text() + skill)
    return state


@pytest.mark.feature("progress-email-state-in-store")
@pytest.mark.parametrize(
    ("kept", "broken", "expected"),
    [
        ("", "", True),
        ('command("sent", repo, {"left": left, "commits": commits})', "pass", False),
        ('return command("renew", repo)', "return True", False),
        ('"progress-email", action', '"progress-email", "due"', False),
        ('!= "refused":', '== "refused":', False),
    ],
    ids=["shared", "send kept to itself", "renew always granted", "lock never taken", "refusal ends the skill"],
)
def test_the_check_passes_only_when_the_skill_keeps_its_state_in_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str, broken: str, expected: bool
) -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_store.shared
    state = with_email_skill(progress_email_bundle(tmp_path / "bundle"), SKILL.replace(kept, broken) if kept else SKILL)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert fresh_proof.CHECKS[CHECK]() is expected


@pytest.mark.feature("progress-email-state-in-store")
@pytest.mark.parametrize("fault", ["own record", "address shown"])
def test_the_check_fails_once_the_command_keeps_one_computer_apart_or_shows_the_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    state = with_email_skill(progress_email_bundle(tmp_path / "bundle"))
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert fresh_proof.CHECKS[CHECK]()
    change, main = progress_email.change, progress_email.main

    def apart(store: Any, repo: str, home: Path, edit: Any) -> Any:
        return change(store, f"{home.name}-{repo}", home, edit)

    if fault == "own record":
        monkeypatch.setattr(progress_email, "change", apart)
    else:
        monkeypatch.setattr(progress_email, "main", lambda argv: main([*argv, "--address"]))
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("stand-in-status-mail")
def test_the_check_passes_in_the_session_of_a_swarm_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = with_email_skill(progress_email_bundle(tmp_path / "bundle"))
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    seat = sources.RedisSeat("sw", "engineer@abc123-0001", Mock())
    monkeypatch.setattr(sources, "swarm_seat", lambda environ: seat)
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("progress-email-state-in-store")
def test_the_check_fails_without_a_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    assert not fresh_proof.CHECKS[CHECK]()
