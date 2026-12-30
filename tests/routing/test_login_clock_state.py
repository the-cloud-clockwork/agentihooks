import json
from pathlib import Path

import pytest

from scripts import master_claude_login as login

pytestmark = [pytest.mark.unit, pytest.mark.feature("login-clock-leaves-used-slots")]


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_clock_success_waits_for_each_old_reader_answer_and_rejects_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.routing import login_clock_state as state

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(login, "logins", lambda: {1: "account"})
    monkeypatch.setattr(state, "refused_since", lambda number, at: False)
    one, two = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    one.touch()
    two.touch()
    state.begin(1, [str(one), str(two)], 100)
    state.completed(1, 200)
    assert not state.proven()
    answered = {"type": "assistant", "timestamp": "1970-01-01T00:03:21Z", "message": {"role": "assistant"}}
    one.write_text(json.dumps(answered) + "\n")
    assert not state.proven()
    two.write_text(json.dumps({**answered, "isApiErrorMessage": True}) + "\n")
    assert not state.proven()
    two.write_text(json.dumps(answered) + "\n")
    assert state.proven()
    monkeypatch.setattr(state, "refused_since", lambda number, at: True)
    assert not state.proven()


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_no_reader_or_incomplete_reader_observation_never_proves_safety(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.routing import login_clock_state as state

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(login, "logins", lambda: {1: "account"})
    monkeypatch.setattr(state, "refused_since", lambda number, at: False)
    for readers in ([], [""]):
        state.begin(1, readers, 100)
        state.completed(1, 200)
        assert not state.proven()


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_an_interrupted_clock_attempt_requires_an_explicit_master_clearance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.routing import login_clock_state as state

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(login, "logins", lambda: {1: "account"})
    state.begin(1, [], 100)
    assert state.blocked(1)
    with pytest.raises(PermissionError):
        state.clear(1, "engineer")
    assert state.blocked(1)
    state.clear(1, "master")
    assert not state.blocked(1)
