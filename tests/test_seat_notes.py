"""The seat notes reminder on a session's first prompt and after compaction, per harness target."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

SEAT_LINE = "SEAT NOTES: run `agentihooks seat brief`"
TARGETS = ("claude", "codex", "copilot")


def _skip(*args: object) -> None:
    """A prompt step that reads swarm state outside the test's isolation, replaced with nothing."""


def _prompt_output(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str) -> str:
    import hooks.hook_manager as hm
    from hooks.targets import emitter

    if target == "claude":
        monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    for step in ("_swarm_heartbeat", "_swarm_ledger", "_inject_refocus"):
        monkeypatch.setattr(hm, step, _skip)
    emitter.drain()
    capsys.readouterr()
    with patch("hooks._redis.get_redis", return_value=None):
        hm.on_user_prompt_submit(
            {"hook_event_name": "UserPromptSubmit", "session_id": f"seat-{target}", "prompt": "go", "cwd": ""}
        )
        emitter.flush("UserPromptSubmit")
    return capsys.readouterr().out


def _seat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo-swarm")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@323133-4958")


def _unseat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)


@pytest.mark.parametrize("target", TARGETS)
def test_a_seated_session_gets_the_seat_notes_line_on_a_user_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    _seat(monkeypatch)

    out = _prompt_output(monkeypatch, capsys, target)

    assert SEAT_LINE in out
    if target != "claude":
        envelope = json.loads(out.strip().splitlines()[-1])
        assert SEAT_LINE in json.dumps(envelope)


@pytest.mark.parametrize("target", TARGETS)
def test_an_unseated_session_gets_no_seat_notes_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    _unseat(monkeypatch)

    assert "SEAT NOTES" not in _prompt_output(monkeypatch, capsys, target)


@pytest.mark.feature("context-once-not-on-cadence")
def test_the_seat_notes_line_comes_once_and_again_after_compaction(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import hooks.hook_manager as hm

    _seat(monkeypatch)
    assert SEAT_LINE in _prompt_output(monkeypatch, capsys, "claude")
    assert SEAT_LINE not in _prompt_output(monkeypatch, capsys, "claude")
    monkeypatch.setattr(hm, "_run_start_conditions", _skip)
    monkeypatch.setattr(hm, "_swarm_ledger", _skip)
    with patch("hooks._redis.get_redis", return_value=None):
        hm.on_session_start({"hook_event_name": "SessionStart", "session_id": "seat-claude", "source": "compact"})
    capsys.readouterr()
    assert SEAT_LINE in _prompt_output(monkeypatch, capsys, "claude")
    assert SEAT_LINE not in _prompt_output(monkeypatch, capsys, "claude")


@pytest.mark.feature("context-once-not-on-cadence")
def test_the_seat_marker_goes_at_session_end_and_an_unnamed_session_writes_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import hooks.hook_manager as hm
    from hooks import config
    from hooks.context import seat_notes

    _seat(monkeypatch)
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    told: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda line, *a, **k: told.append(line))
    seat_notes.inject("")
    seat_notes.inject("")
    assert len(told) == 2 and not (tmp_path / "seat_notes").exists()
    seat_notes.inject("s1")
    assert (tmp_path / "seat_notes" / "s1.told").exists()
    monkeypatch.setattr(hm, "_hive_join", _skip)
    with patch("hooks._redis.get_redis", return_value=None):
        hm.on_session_end({"hook_event_name": "SessionEnd", "session_id": "s1"})
    assert not (tmp_path / "seat_notes" / "s1.told").exists()


def test_a_swarm_without_an_agent_name_is_not_a_seat() -> None:
    from hooks.context.seat_notes import reminder

    assert reminder({"AGENTIHOOKS_SWARM": "demo-swarm", "AGENTIHOOKS_AGENT_NAME": "someone"}) == ""
    assert reminder({"AGENTIHOOKS_AGENT_NAME": "engineer@323133-4958"}) == ""


@pytest.mark.feature("seat-brief")
def test_the_line_names_the_seat_brief_command() -> None:
    from hooks.context.seat_notes import reminder

    line = reminder({"AGENTIHOOKS_SWARM": "demo-swarm", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-0001"})

    assert line == (
        "SEAT NOTES: run `agentihooks seat brief` before your first command: it prints the culture, handoff, latest "
        "recap and canon your seat holds whole, then its newest own notes within a byte budget, and names the command that reads the notes it left out."
    )
