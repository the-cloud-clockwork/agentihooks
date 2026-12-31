import json
from pathlib import Path

import pytest

from scripts import master_claude_login as login

pytestmark = [pytest.mark.unit, pytest.mark.feature("login-clock-leaves-used-slots")]


@pytest.fixture(autouse=True)
def shared_state(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.routing import login_clock_state as state

    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")
    monkeypatch.setattr(state.swarm_store, "connect", lambda environ: SimpleNamespace(redis=None))
    monkeypatch.setattr(state.hive_state, "records", lambda redis, identity: shared)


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


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_a_stopped_attempt_is_shared_by_machines_and_cleared_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.routing import login_clock_state as state

    monkeypatch.setattr(login, "logins", lambda: {1: "account"})
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path / "first"))
    state.begin(1, [], 100)
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path / "second"))
    assert state.blocked(1)
    with pytest.raises(PermissionError):
        state.begin(1, [], 200)
    state.clear(1, "master")
    assert not state.blocked(1)
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path / "first"))
    assert not state.blocked(1)


@pytest.mark.feature("login-machine-chosen")
def test_one_machine_at_a_time_holds_the_renewal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.routing import login_clock_state as state

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path / "first"))
    with state.alone():
        monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", str(tmp_path / "second"))
        with pytest.raises(login.LoginRefused, match="another machine"), state.alone():
            pytest.fail("two machines renew at once")
    with state.alone():
        pass


@pytest.mark.feature("login-machine-chosen")
def test_a_sign_in_that_fails_frees_the_renewal_and_keeps_its_own_reason() -> None:
    from scripts.routing import login_clock_state as state

    with pytest.raises(login.LoginRefused, match="captcha"), state.alone():
        raise login.LoginRefused("captcha")
    with state.alone():
        pass


@pytest.mark.feature("login-machine-chosen")
def test_shared_records_that_do_not_answer_allow_no_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import login_clock_state as state

    def silent(environ: object) -> None:
        raise OSError("no answer")

    monkeypatch.setattr(state.swarm_store, "connect", silent)
    with pytest.raises(login.LoginRefused, match="shared records"), state.alone():
        pytest.fail("a renewal ran without the shared records")
