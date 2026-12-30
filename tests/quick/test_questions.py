import json
import os
from pathlib import Path

import pytest

from hooks import common, hook_manager
from hooks.context import operator_mode
from hooks.targets.normalizer import normalize_payload
from scripts.quick import member, paths, registry

pytestmark = pytest.mark.unit

SID = "quick-question-session"
QUICK = "quick-question-proof"
MODE = "AGENTIHOOKS_QUICK_WORKER_QUESTIONS"
ROUTES = ("AskUserQuestion", "request_user_input", "Elicitation")


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (
        "AGENTIHOOKS_SWARM",
        "AGENTIHOOKS_AGENT_NAME",
        "AGENTIHOOKS_SWARM_TASK",
        member.QUICK_ENV,
        member.SEAT_ENV,
        member.DIR_ENV,
        "HERDR_PANE_ID",
        MODE,
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    log = tmp_path / "hooks.log"
    monkeypatch.setattr(common, "LOG_FILE", str(log))
    monkeypatch.setattr(common, "LOG_ENABLED", True)
    return log


def _seat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, binding: str = "launch") -> None:
    folder = tmp_path / "quick"
    registry.save(
        folder,
        registry.Swarm(
            QUICK,
            "/work",
            (
                registry.Seat(1, "master", "w1:p1", "claude", "quick-master"),
                registry.Seat(2, "eng-1", "w1:p2", "codex", "quick-worker"),
            ),
        ),
    )
    if binding == "launch":
        for key, value in {member.QUICK_ENV: QUICK, member.SEAT_ENV: seat, member.DIR_ENV: str(folder)}.items():
            monkeypatch.setenv(key, value)
    else:
        paths.register(os.environ, QUICK, folder)
        monkeypatch.setenv("HERDR_PANE_ID", "w1:p1" if seat == "master" else "w1:p2")


def _question(route: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> str | None:
    if route == "Elicitation":
        capsys.readouterr()
        hook_manager.on_elicitation({"session_id": SID, "mcp_server_name": "proof", "message": "Private choice"})
        output = capsys.readouterr().out
        if output.strip():
            assert json.loads(output) == {"hookSpecificOutput": {"hookEventName": "Elicitation", "action": "decline"}}
            return "declined"
        return None
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex" if route == "request_user_input" else "claude")
    payload = normalize_payload({"session_id": SID, "tool_name": route, "tool_input": {"questions": []}})
    try:
        hook_manager.on_pre_tool_use(payload)
    except hook_manager.BlockAction as error:
        return str(error)
    return None


def _observations(log: Path) -> list[dict[str, object]]:
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [row["payload"] for row in rows if row["message"] == "quick worker question"]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.feature("quick-worker-questions-declined")
def test_quick_worker_observes_questions_before_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated: Path, route: str
) -> None:
    _seat(tmp_path, monkeypatch, "eng-1")
    assert _question(route, capsys, monkeypatch) is None
    assert _observations(isolated) == [
        {
            "mode": "observe",
            "quick": QUICK,
            "seat": "eng-1",
            "session": SID,
            "source": "Elicitation" if route == "Elicitation" else "AskUserQuestion",
        }
    ]
    assert "Private choice" not in isolated.read_text()


@pytest.mark.parametrize("binding", ("launch", "pane"))
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.feature("quick-worker-questions-declined")
def test_enforced_quick_worker_declines_questions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated: Path,
    route: str,
    binding: str,
) -> None:
    _seat(tmp_path, monkeypatch, "eng-1", binding)
    monkeypatch.setenv(MODE, "enforce")
    operator_mode.observe(SID, "operator on", True)
    refusal = _question(route, capsys, monkeypatch)
    assert refusal
    if route != "Elicitation":
        assert f"master@{QUICK}" in refusal
        assert "agentihooks msg send" in refusal
        assert "operator on" not in refusal
    assert _observations(isolated)[0]["mode"] == "enforce"


@pytest.mark.parametrize("mode", ("observe", "enforce"))
@pytest.mark.parametrize("seat", ("master", "plain"))
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.feature("quick-worker-questions-declined")
def test_quick_master_and_plain_session_keep_questions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated: Path,
    route: str,
    seat: str,
    mode: str,
) -> None:
    if seat == "master":
        _seat(tmp_path, monkeypatch, seat)
    monkeypatch.setenv(MODE, mode)
    assert _question(route, capsys, monkeypatch) is None
    assert _observations(isolated) == []


@pytest.mark.feature("quick-worker-questions-declined")
def test_quick_worker_does_not_observe_unrelated_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    _seat(tmp_path, monkeypatch, "eng-1")
    monkeypatch.setenv(MODE, "enforce")
    assert operator_mode.question_block("Read", SID) == ""
    assert _observations(isolated) == []
