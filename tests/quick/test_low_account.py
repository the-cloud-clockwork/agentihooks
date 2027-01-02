"""A quick swarm seat whose account runs low hands off inside its own seat; every other session keeps its words."""

import time
from pathlib import Path

import pytest

from hooks.context import quota_policy
from scripts.feature_checks import quick_low_account
from scripts.quick import member, paths
from scripts.swarm import fresh_proof
from tests.quick import live_swarm

pytestmark = pytest.mark.unit

NEW_TERMINAL = "init-agent"


def _low() -> quota_policy.Decision:
    target = quota_policy.Candidate("beta", 40.0, 0, time.time(), cap=2)
    return quota_policy.Decision("handoff", "week", "alpha", 98.5, None, target, (target,))


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "quick-proof"
    environ = {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / "state")}
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.setattr(quota_policy, "AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr(quota_policy, "handed_off_block", lambda session_id: None)
    live_swarm.up(folder, environ)
    return folder


def _sit(monkeypatch: pytest.MonkeyPatch, folder: Path, seat: str) -> None:
    if seat == "master":
        monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
        return
    monkeypatch.setenv("HERDR_PANE_ID", live_swarm.WORKER_PANE)
    monkeypatch.setenv(member.DIR_ENV, str(folder))
    monkeypatch.setenv(member.SEAT_ENV, seat)


@pytest.mark.feature("quick-low-account-in-seat")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("seat", ["master", "eng-1"])
def test_a_quick_seat_on_a_low_account_hands_off_in_its_own_pane_and_name(
    crew: Path, monkeypatch: pytest.MonkeyPatch, seat: str, harness: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", harness)
    _sit(monkeypatch, crew, seat)
    monkeypatch.setattr(quota_policy, "evaluate", lambda session_id: _low())
    blocked, text = quota_policy.pretool("proof-session", "Bash", "/repo")
    assert blocked is None and text is not None
    assert text.startswith("QUOTA HANDOFF REQUIRED — 7-day quota 98.5% used (limit 98%) on alpha.")
    assert "run `agentihooks quick handoff --reason quota` and stop" in text
    assert "in this pane, under the same name and on an account with room" in text
    assert str(paths.handoff(crew, seat)) in text
    assert NEW_TERMINAL not in text


@pytest.mark.feature("quick-low-account-in-seat")
def test_a_session_in_no_quick_seat_still_moves_to_a_new_terminal(crew: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p9")
    text = quota_policy.render(_low(), "proof-session", "/repo")
    assert "2. Run: agentihooks init-agent --handoff" in text and "quick handoff" not in text


@pytest.mark.feature("quick-low-account-in-seat")
def test_a_quick_master_that_holds_a_ledger_seat_keeps_the_ledger_handoff(
    crew: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, crew, "master")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    text = quota_policy.render(_low(), "proof-session", "/repo")
    assert "agentihooks swarm demo handoff DOC --reason quota" in text and "quick handoff" not in text


@pytest.mark.feature("quick-low-account-in-seat")
def test_a_quick_seat_with_no_account_left_still_gets_the_stop(crew: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stop = quota_policy.Decision("stop", "week", "alpha", 98.5, None, None, ())
    plain = quota_policy.render(stop, "proof-session", "/repo")
    _sit(monkeypatch, crew, "eng-1")
    assert quota_policy.render(stop, "proof-session", "/repo") == plain
    assert plain.startswith("QUOTA STOP")


@pytest.mark.feature("quick-low-account-in-seat")
@pytest.mark.parametrize(
    ("seat", "ending"),
    [
        ("eng-1", "tells this seat to hand off in its own pane, on another account."),
        ("", "moves this conversation to another account with a handoff that resumes it."),
    ],
)
def test_the_early_warning_promises_a_quick_codex_seat_no_resumed_conversation(
    crew: Path, monkeypatch: pytest.MonkeyPatch, seat: str, ending: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    if seat:
        _sit(monkeypatch, crew, seat)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (91.0, None))
    monkeypatch.setattr("hooks.context.account_sessions.session_account", lambda pid: "alpha")
    text = quota_policy.early_warning("proof-session")
    assert text is not None and text.endswith(f"at 98% used the quota policy {ending}")


@pytest.mark.feature("quick-low-account-in-seat")
def test_the_fresh_check_fails_once_a_quick_seat_is_sent_away_or_another_session_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["quick-low-account-in-seat"]
    assert check is quick_low_account.told and check()
    with monkeypatch.context() as patched:
        patched.setattr(member, "find", lambda environ: None)
        assert not check()
    words = quota_policy.render
    with monkeypatch.context() as patched:
        patched.setattr(
            quota_policy,
            "render",
            lambda decision, session, cwd: words(decision, session, cwd).replace("init-agent", ""),
        )
        assert not check()
