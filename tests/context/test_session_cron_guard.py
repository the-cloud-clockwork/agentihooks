"""A recurring schedule aimed at the agent session is refused at the pre tool hook on every harness, while seat
crons, one shot wakes, swarm waits and text that only mentions cron pass."""

import io
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import master_coding
from hooks.context.session_cron_guard import refusal
from hooks.hook_manager import BlockAction
from scripts.quick import root_cron
from scripts.scheduler import commands
from tests.quick import live_swarm

pytestmark = pytest.mark.unit

REFUSAL = (
    "A recurring schedule owned by this session is refused because it ends with the session. "
    'Aim it at a seat on the durable scheduler: agentihooks cron add --expr "<cron>" --tz UTC --seat SEAT@SLUG '
    '"<prompt>". One shot wakes stay open: agentihooks timer add, ScheduleWakeup, CronCreate with recurring false, '
    "or agentihooks swarm SLUG wait."
)
SESSION_CRON = 'agentihooks cron add --expr "*/30 * * * *" --session sid-1 check in'
NATIVE = {"cron": "*/30 * * * *", "prompt": "check in"}
TOOL = {"message": "check in", "expression": "*/30 * * * *", "name": "sid-1"}
FLAGS = (
    "QUOTA_POLICY_ENABLED",
    "QUOTA_USAGE_INJECTION_ENABLED",
    "BRAIN_ENABLED",
    "ENFORCEMENT_INJECTION_ENABLED",
    "RETRY_BREAKER_ENABLED",
    "CONTEXT_AUDIT_ENABLED",
)
WORKER = {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_TASK": "t7", "AGENTIHOOKS_AGENT_NAME": "engineer@abc123-0001"}
UNSET = ("AGENTIHOOKS_SWARM_LANE", "AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN")


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as a swarm engineer, the only session the guard holds to seat crons."""
    for key, value in WORKER.items():
        monkeypatch.setenv(key, value)
    for name in UNSET:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def pre_tool_use(agent: None, monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str, dict[str, Any]], None]:
    """Run one tool call through the pre tool hook as the named harness sends it."""
    from hooks import config, hook_manager
    from hooks.targets.normalizer import normalize_payload
    from tests.store_double import StoreDouble

    fake = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: SimpleNamespace(redis=fake))
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    for flag in FLAGS:
        monkeypatch.setattr(config, flag, False)

    def call(target: str, tool_name: str, tool_input: dict[str, Any]) -> None:
        monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
        payload = {"tool_name": tool_name, "tool_input": tool_input, "session_id": "session-cron-guard"}
        hook_manager.on_pre_tool_use(normalize_payload(payload))

    return call


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize(
    ("target", "tool_name", "tool_input"),
    [
        ("claude", "CronCreate", NATIVE),
        ("claude", "CronCreate", {**NATIVE, "recurring": True}),
        ("claude", "CronCreate", {**NATIVE, "recurring": 0}),
        ("claude", "mcp__wrapper__cronCreate", NATIVE),
        ("claude", "mcp__agentihooks__cron_add", {**TOOL, "target": "session"}),
        ("codex", "mcp__agentihooks__cron_add", {**TOOL, "target": "session"}),
        ("claude", "Bash", {"command": SESSION_CRON}),
        ("codex", "exec", {"cmd": SESSION_CRON}),
        ("copilot", "bash", {"command": SESSION_CRON}),
        ("claude", "Bash", {"command": 'agentihooks cron add --expr "0 * * * *" --session=sid-1 hourly'}),
        ("claude", "Bash", {"command": 'agentihooks cron add --expr "0 * * * *" --ses sid-1 hourly'}),
        ("claude", "Bash", {"command": f"/home/me/.local/bin/{SESSION_CRON}"}),
        ("claude", "Bash", {"command": f"env AGENTIHOOKS_AGENT_NAME=me {SESSION_CRON}"}),
        ("claude", "Bash", {"command": f"sh -c '{SESSION_CRON}'"}),
    ],
    ids=[
        "native-default",
        "native-recurring",
        "native-recurring-not-false",
        "native-wrapped",
        "tool-session-claude",
        "tool-session-codex",
        "shell-claude",
        "shell-codex",
        "shell-copilot",
        "shell-equals",
        "shell-prefix",
        "shell-path",
        "shell-env",
        "shell-wrapped",
    ],
)
def test_a_recurring_schedule_aimed_at_the_session_is_refused(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], target: str, tool_name: str, tool_input: dict[str, Any]
) -> None:
    with pytest.raises(BlockAction) as refused:
        pre_tool_use(target, tool_name, tool_input)
    assert str(refused.value) == REFUSAL


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        ("CronCreate", {**NATIVE, "recurring": False}),
        ("ScheduleWakeup", {"delaySeconds": 1200, "prompt": "check in", "reason": "waiting"}),
        ("mcp__agentihooks__cron_add", {**TOOL, "target": "seat", "name": "master@sw"}),
        ("mcp__agentihooks__timer_add", {"message": "wake", "delay": "300", "target": "session", "name": "sid-1"}),
        ("Bash", {"command": 'agentihooks cron add --expr "*/30 * * * *" --tz UTC --seat master@sw check in'}),
        ("Bash", {"command": 'agentihooks cron add --expr "*/30 * * * *" --se sid-1 check in'}),
        ("Bash", {"command": 'agentihooks timer add --at "2026-12-04T18:00:00+00:00" --session sid-1 "window reset"'}),
        ("Bash", {"command": 'agentihooks swarm sw wait 30 --reason "quota window"'}),
        ("Bash", {"command": 'othertool cron add --expr "0 * * * *" --session sid-1 x'}),
        ("Bash", {"command": f"echo '{SESSION_CRON}'"}),
        ("Bash", {"command": "grep -rn 'cron add --session' docs"}),
        ("Read", {"file_path": "/repo/README.md"}),
    ],
    ids=[
        "native-one-shot",
        "wakeup",
        "tool-seat",
        "tool-session-timer",
        "shell-seat",
        "shell-ambiguous-prefix",
        "shell-session-timer",
        "swarm-wait",
        "other-tool",
        "echo",
        "grep",
        "read",
    ],
)
def test_seat_crons_one_shot_wakes_and_plain_mentions_pass(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], tool_name: str, tool_input: dict[str, Any]
) -> None:
    pre_tool_use("claude", tool_name, tool_input)


@pytest.mark.feature("session-cron-block")
@pytest.mark.usefixtures("pre_tool_use")
@pytest.mark.parametrize(
    ("target", "stdin", "envelope"),
    [
        ("claude", {"hook_event_name": "PreToolUse", "tool_name": "CronCreate", "tool_input": NATIVE}, ""),
        ("codex", {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": SESSION_CRON}}, ""),
        (
            "copilot",
            {"toolCalls": [{"name": "bash", "args": json.dumps({"command": SESSION_CRON})}]},
            json.dumps({"decision": "block", "reason": REFUSAL}),
        ),
    ],
    ids=["claude", "codex", "copilot"],
)
def test_each_harness_gets_its_refusal_envelope_and_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
    stdin: dict[str, Any],
    envelope: str,
) -> None:
    from hooks import hook_manager

    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setenv("AGENTIHOOKS_COPILOT_EVENT", "preToolUse")
    monkeypatch.setattr(
        hook_manager.sys, "stdin", io.StringIO(json.dumps({"session_id": "session-cron-guard", **stdin}))
    )
    monkeypatch.setattr(hook_manager.os, "_exit", hook_manager.sys.exit)
    with pytest.raises(SystemExit) as exited:
        hook_manager.main()
    out, err = capsys.readouterr()
    assert exited.value.code == 2
    assert REFUSAL in err.splitlines()
    assert [line for line in out.splitlines() if '"decision"' in line] == ([envelope] if envelope else [])


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Bash", "tool_input": {"command": 'agentihooks cron add --session sid-1 --expr "0 * * * *" x'}},
        {"tool_name": "Bash", "tool_input": {"command": "  agentihooks   cron add   --sessio sid-1  x"}},
    ],
    ids=["session-first", "longer-prefix"],
)
def test_the_session_option_is_refused_wherever_it_sits(agent: None, payload: dict[str, Any]) -> None:
    assert refusal(payload) == REFUSAL


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Bash", "tool_input": "agentihooks cron add --session sid-1 x"},
        {"tool_name": "Bash", "tool_input": {"command": ["agentihooks", "cron", "add", "--session", "sid-1"]}},
        {"tool_name": "Bash", "tool_input": {"command": "agentihooks cron add --session 'sid-1 x"}},
        {"tool_input": {"cron": "*/30 * * * *", "prompt": "check in"}},
    ],
    ids=["input-not-a-mapping", "command-not-text", "unparsed-command", "no-tool-name"],
)
def test_a_call_the_guard_cannot_read_passes_to_the_other_guards(agent: None, payload: dict[str, Any]) -> None:
    assert refusal(payload) is None


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("name", [None, "", "s-261204-174800", "operator"], ids=["unset", "empty", "session", "word"])
def test_a_session_outside_any_swarm_keeps_its_session_crons(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, name: str | None
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    if name is None:
        monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    else:
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    pre_tool_use("claude", "CronCreate", NATIVE)
    pre_tool_use("claude", "mcp__agentihooks__cron_add", {**TOOL, "target": "session"})
    pre_tool_use("claude", "Bash", {"command": SESSION_CRON})


@pytest.fixture
def unnamed(agent: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run as a session started by hand: no swarm variable of its own and an empty folder of master seats."""
    for key in WORKER:
        monkeypatch.delenv(key)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("kind", ["master", "slave", "engineer", "expert"])
def test_every_launched_seat_kind_is_refused_the_call_claude_sends(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", f"{kind}@abc123-0001")
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", {**NATIVE, "recurring": True})
    assert str(refused.value) == REFUSAL


@pytest.mark.feature("session-cron-block")
def test_a_master_seat_taken_by_hand_is_refused_and_keeps_seat_crons_and_one_shot_wakes(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], unnamed: None
) -> None:
    master_coding.record_seat("session-cron-guard", "rig", "master@abc123-0001")
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", {**NATIVE, "recurring": True})
    assert str(refused.value) == REFUSAL
    pre_tool_use("claude", "CronCreate", {**NATIVE, "recurring": False})
    pre_tool_use("claude", "Bash", {"command": 'agentihooks cron add --expr "0 * * * *" --seat master@rig check in'})


QUICK_REFUSAL = (
    "A recurring schedule owned by this session is refused because it ends with the session. "
    'Aim it at your quick swarm seat on the durable scheduler: agentihooks cron add --expr "<cron>" --tz UTC '
    '--seat {seat} "<prompt>". One shot wakes stay open: agentihooks timer add, ScheduleWakeup or CronCreate with '
    "recurring false."
)


@pytest.fixture
def quick_folder(unnamed: None, tmp_path: Path) -> Path:
    """The folder of a live quick swarm on this host; the session itself holds no seat of it yet."""
    folder = tmp_path / "quick"
    live_swarm.up(folder, os.environ)
    return folder


def _sit(monkeypatch: pytest.MonkeyPatch, folder: Path, address: str) -> None:
    """Make this session the quick seat: a master by the pane it sits in, a worker by its launch variables."""
    if address == live_swarm.MASTER:
        monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
        return
    for key, value in live_swarm.launched(folder).items():
        monkeypatch.setenv(key, value)


QUICK_SEATS = pytest.mark.parametrize("address", [live_swarm.MASTER, live_swarm.WORKER], ids=["master", "worker"])


@pytest.mark.feature("session-cron-block")
@QUICK_SEATS
def test_a_quick_swarm_seat_is_refused_with_the_seat_cron_that_reaches_it(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    quick_folder: Path,
    address: str,
) -> None:
    _sit(monkeypatch, quick_folder, address)
    calls = [
        ("CronCreate", {**NATIVE, "recurring": True}),
        ("mcp__agentihooks__cron_add", {**TOOL, "target": "session"}),
        ("Bash", {"command": SESSION_CRON}),
    ]
    for tool_name, tool_input in calls:
        with pytest.raises(BlockAction) as refused:
            pre_tool_use("claude", tool_name, tool_input)
        assert str(refused.value) == (MASTER_REFUSAL if address == live_swarm.MASTER else WORKER_REFUSAL)
    assert commands.target_slot("seat", address).record()["kind"] == "quick"


ROOT_CALL = {"cron": "*/30 * * * *", "prompt": root_cron.PROMPT}
WORKER_REFUSAL = QUICK_REFUSAL.format(seat=live_swarm.WORKER)
MASTER_REFUSAL = (
    f"{QUICK_REFUSAL.format(seat=live_swarm.MASTER)} The one recurring session cron a quick swarm master sets is its "
    f"Session Root Cron: {root_cron.CALL}"
)


@pytest.mark.feature("session-cron-block")
def test_the_master_of_a_quick_swarm_passes_with_its_session_root_cron_word_for_word(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, quick_folder: Path
) -> None:
    _sit(monkeypatch, quick_folder, live_swarm.MASTER)
    pre_tool_use("claude", "CronCreate", ROOT_CALL)
    pre_tool_use("claude", "CronCreate", {**ROOT_CALL, "recurring": True})
    near = ({"cron": "*/5 * * * *"}, {"prompt": f"{root_cron.PROMPT} And more."}, {"prompt": "Session Root Cron"})
    for changed in near:
        with pytest.raises(BlockAction) as refused:
            pre_tool_use("claude", "CronCreate", {**ROOT_CALL, **changed})
        assert str(refused.value) == MASTER_REFUSAL


@pytest.mark.feature("session-cron-block")
def test_a_second_session_root_cron_is_refused_while_the_file_holds_the_first(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, quick_folder: Path
) -> None:
    from hooks.context import session_crons

    _sit(monkeypatch, quick_folder, live_swarm.MASTER)
    session_crons.record({"tool_name": "CronCreate", "tool_input": ROOT_CALL, "tool_response": {"id": "j1"}})
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", ROOT_CALL)
    assert str(refused.value) == (
        "The Session Root Cron already runs in this session, and a quick swarm master runs one. CronList shows it; "
        "when it lists none, the list is recorded and the call passes."
    )
    session_crons.record({"tool_name": "CronList", "tool_input": {}, "tool_response": {"jobs": []}})
    pre_tool_use("claude", "CronCreate", ROOT_CALL)


@pytest.mark.feature("session-cron-block")
def test_a_quick_worker_and_a_swarm_seat_are_refused_the_session_root_cron(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", ROOT_CALL)
    assert str(refused.value) == REFUSAL
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    folder = tmp_path / "quick"
    live_swarm.up(folder, os.environ)
    monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", ROOT_CALL)
    assert str(refused.value) == REFUSAL
    for name in WORKER:
        monkeypatch.delenv(name)
    monkeypatch.delenv("HERDR_PANE_ID")
    _sit(monkeypatch, folder, live_swarm.WORKER)
    with pytest.raises(BlockAction) as refused:
        pre_tool_use("claude", "CronCreate", ROOT_CALL)
    assert str(refused.value) == WORKER_REFUSAL


@pytest.mark.feature("session-cron-block")
@QUICK_SEATS
def test_a_quick_swarm_seat_keeps_seat_crons_and_one_shot_wakes(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    quick_folder: Path,
    address: str,
) -> None:
    _sit(monkeypatch, quick_folder, address)
    pre_tool_use("claude", "CronCreate", {**NATIVE, "recurring": False})
    pre_tool_use("claude", "ScheduleWakeup", {"delaySeconds": 1200, "prompt": "check in", "reason": "waiting"})
    pre_tool_use("claude", "Bash", {"command": f'agentihooks cron add --expr "0 * * * *" --seat {address} check in'})


@pytest.mark.feature("session-cron-block")
def test_a_session_beside_a_quick_swarm_and_one_whose_quick_swarm_stopped_keep_their_session_crons(
    pre_tool_use: Callable[[str, str, dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch, quick_folder: Path
) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", "w9:p9")
    pre_tool_use("claude", "CronCreate", NATIVE)
    live_swarm.stop(quick_folder, os.environ)
    for address in (live_swarm.MASTER, live_swarm.WORKER):
        _sit(monkeypatch, quick_folder, address)
        pre_tool_use("claude", "CronCreate", NATIVE)


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize(
    "text",
    ['{"slug": "rig", "name": "operator"}', '{"slug": "rig", "name": 5}', '{"slug": "rig"}', "[]", "{"],
    ids=["no-agent-name", "name-not-text", "no-name", "not-a-mapping", "not-json"],
)
def test_a_seat_file_that_names_no_agent_leaves_the_session_its_crons(unnamed: None, text: str) -> None:
    path = master_coding.seat_path("sid-1")
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert refusal({"session_id": "sid-1", "tool_name": "CronCreate", "tool_input": NATIVE}) is None
