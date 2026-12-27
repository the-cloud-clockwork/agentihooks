"""A text an agent types into another pane is not filed as the operator's words, and his own words always are."""

import os
import time
from pathlib import Path

import pytest

from hooks import config, hook_manager
from hooks.context import operator_words
from scripts import herdr_host
from scripts.events import memory

pytestmark = pytest.mark.unit

PANE = "w4:p2"
SLUG = "demo"
MASTER = "master@a1-1"
LAUNCH = "You are master@a1-1, the master of swarm demo"
TEXT = "read the handoff and go on with the drill"
HIS = "stop the drill and tell me what runs"


@pytest.fixture(autouse=True)
def _pane(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AGENTIHOOKS_TARGET", "AGENTIHOOKS_WORKER_RUN", "AGENTIHOOKS_QUICK_SEAT", "AGENTIHOOKS_SWARM_TASK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", MASTER)
    monkeypatch.setenv("HERDR_PANE_ID", PANE)
    bus = memory.open_bus(memory.BusConfig())
    monkeypatch.setattr(operator_words, "_SHARED", [bus.state(operator_words.BUCKET)])


def _runs(command: str) -> None:
    hook_manager._check_shell_guards(
        {"session_id": "sender", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(Path.cwd())}
    )


def _says(prompt: str, session: str = "m1") -> bool:
    return hook_manager._operator_words({"session_id": session, "prompt": prompt})


def _filed(prompt: str) -> bool:
    return operator_words.message(MASTER, prompt) != ""


@pytest.fixture
def opened() -> None:
    assert not _says(LAUNCH)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
@pytest.mark.parametrize(
    "command",
    [
        f'herdr agent prompt {PANE} "{TEXT}"',
        f'herdr agent prompt master-a1-1 "{TEXT}" --wait',
        f"herdr pane run {PANE} '{TEXT}' 2>&1 | tail -3",
        f"herdr pane run {PANE} {TEXT} > /dev/null",
        f'cd /srv && /usr/local/bin/herdr pane send-text {PANE} "{TEXT}"; herdr pane send-keys {PANE} Enter',
        f'M="{TEXT}"\nherdr pane send-text {PANE} "$M"',
        f'P={PANE}; for one in "$P"; do timeout 5 herdr agent prompt "$one" "{TEXT}"; done',
        f'herdr agent prompt {PANE} "read the handoff $(cat how.txt) with the ${{WHAT}}"',
    ],
)
def test_a_text_an_agent_sends_into_the_pane_is_not_filed_as_his(command: str) -> None:
    _runs(command)
    assert not _says(TEXT)
    assert not _filed(TEXT)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_a_long_text_that_arrives_as_a_pasted_block_is_not_filed_as_his() -> None:
    _runs(f'herdr pane send-text {PANE} "{TEXT}. $(cat notice.txt)"')
    arrived = f'<pasted_content id="a1">\n{TEXT}. The notice\nof the day.\n</pasted_content id="a1">'
    assert not _says(arrived)
    assert not _filed(arrived)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_a_text_our_own_helper_types_is_not_filed_as_his(monkeypatch: pytest.MonkeyPatch) -> None:
    arrived: list[bool] = []

    def cli(args: list[str], environ: dict[str, str]) -> dict[str, str]:
        arrived.append(_says(args[-1]))
        return {}

    monkeypatch.setattr(herdr_host, "_cli", cli)
    assert herdr_host.prompt(PANE, TEXT, {})
    assert arrived == [False]
    assert not _filed(TEXT)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_he_repeats_what_an_agent_typed_and_his_words_are_filed() -> None:
    _runs(f'herdr agent prompt {PANE} "{TEXT}"')
    assert not _says(TEXT)
    assert _says(TEXT)
    assert _filed(TEXT)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_a_text_sent_twice_is_left_out_twice() -> None:
    for _ in range(2):
        _runs(f'herdr agent prompt {PANE} "{TEXT}"')
    assert [_says(TEXT) for _ in range(3)] == [False, False, True]


@pytest.mark.feature("pane-text-of-agents-not-his")
def test_one_send_to_several_agents_is_left_out_in_each_of_them() -> None:
    for session in ("m1", "m2"):
        assert not _says(LAUNCH, session)
    _runs(f'for one in master-a1-1 master-a1-2; do herdr agent prompt "$one" "{TEXT}"; done')
    assert [_says(TEXT, session) for session in ("m1", "m2", "m1")] == [False, False, True]


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
@pytest.mark.parametrize(
    "command",
    [
        "ls",
        f'git commit -m "herdr agent prompt {PANE} {TEXT}"',
        f'herdr agent prompt w4:p9 "{TEXT}"',
        f'P=w4:p9; herdr agent prompt "$P" "{TEXT}"',
        f'herdr agent prompt {PANE} "{TEXT} now"',
        f'herdr agent prompt {PANE} "$(cat how.txt)"',
        f"herdr pane send-keys {PANE} Enter",
        f"herdr pane send-text {PANE}",
        "herdr agent list",
    ],
)
def test_his_own_words_are_filed_whatever_else_agents_run(command: str) -> None:
    _runs(command)
    assert _says(TEXT)
    assert _filed(TEXT)
    assert _says(HIS)
    assert _filed(HIS)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_after_ten_minutes_the_same_words_are_his_though_agents_kept_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    _runs(f'herdr agent prompt {PANE} "{TEXT}"')
    later = time.time() + 601
    monkeypatch.setattr("time.time", lambda: later - 300)
    for kept in (config.AGENTIHOOKS_HOME / "hook-state").rglob("*.json"):
        os.utime(kept, (later - 300, later - 300))
    _runs(f'herdr agent prompt {PANE} "another text for the same pane"')
    for kept in (config.AGENTIHOOKS_HOME / "hook-state").rglob("*.json"):
        os.utime(kept, (later - 300, later - 300))
    monkeypatch.setattr("time.time", lambda: later)
    assert _says(TEXT)
    assert not _says("another text for the same pane")


@pytest.mark.feature("pane-text-of-agents-not-his")
def test_his_first_words_are_filed_when_the_session_was_opened_by_a_pane_text() -> None:
    _runs(f'herdr agent prompt {PANE} "{LAUNCH}"')
    assert not _says(LAUNCH)
    assert _says(HIS)
    assert _filed(HIS)


@pytest.mark.feature("pane-text-of-agents-not-his")
@pytest.mark.usefixtures("opened")
def test_the_time_he_typed_is_not_moved_by_a_pane_text_and_the_text_stays_left_out() -> None:
    _runs(f'herdr agent prompt {PANE} "{TEXT}"')
    payload = {"session_id": "m1", "prompt": TEXT}
    assert not hook_manager._keep_typed_time(payload)
    assert not hook_manager._operator_words(payload)
    assert hook_manager._keep_typed_time({"session_id": "m1", "prompt": HIS})
