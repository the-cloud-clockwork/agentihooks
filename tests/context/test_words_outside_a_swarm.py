"""Words the operator types in a named session with no swarm reach the shared store, and texts of agents never do."""

import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hooks import hook_manager
from hooks.context import operator_words
from scripts.events import memory

NAME = "antoncore"
LAUNCH = "You are the lab engineer, read the handoff first"
TYPED = "no docker jobs off, nothing moves"


@pytest.fixture(autouse=True)
def _outside(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_WORKER_RUN", "AGENTIHOOKS_QUICK_SEAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    bus = memory.open_bus(memory.BusConfig())
    monkeypatch.setattr(operator_words, "_SHARED", [bus.state(operator_words.BUCKET)])


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Make a real process with the given arguments the agent that ran the hook."""
    running: list[subprocess.Popen[bytes]] = []

    def start(*arguments: str) -> None:
        agent = subprocess.Popen([sys.executable, "-c", "input()", *arguments], stdin=subprocess.PIPE)
        running.append(agent)
        monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: agent.pid)

    yield start
    for agent in running:
        agent.communicate(b"\n")


def _said(prompt: str, session: str = "s1") -> None:
    hook_manager._operator_words({"session_id": session, "prompt": prompt})


def _shared(name: str = NAME) -> list[str]:
    return [row["words"] for row in reversed(operator_words._shared_rows(name))]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_his_prompts_reach_the_shared_store_and_the_launch_prompt_does_not(started: Callable[..., None]) -> None:
    started("--model", "opus", "--", LAUNCH)
    _said(LAUNCH)
    _said(TYPED)
    _said("one more, sent while the agent worked")
    assert _shared() == [TYPED, "one more, sent while the agent worked"]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_first_words_he_types_count_when_the_session_was_started_with_no_prompt(
    started: Callable[..., None],
) -> None:
    started("--model", "opus")
    _said(TYPED)
    _said("and again after a clear", session="s2")
    assert _shared() == [TYPED, "and again after a clear"]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_his_answer_to_a_question_reaches_the_shared_store(started: Callable[..., None]) -> None:
    started()
    hook_manager._operator_words(
        {"session_id": "s1", "tool_name": "AskUserQuestion", "tool_response": {"answers": {"q": "Keep the drive"}}}
    )
    assert _shared() == ["Keep the drive"]


@pytest.mark.feature("words-outside-a-swarm-shared")
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_elsewhere_the_first_prompt_of_a_session_is_held_as_its_launch_prompt(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    started("app-server")
    _said(LAUNCH)
    _said(TYPED)
    assert _shared() == [TYPED]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_process_whose_arguments_cannot_be_read_holds_its_first_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: 0)
    _said(LAUNCH)
    _said(TYPED)
    assert _shared() == [TYPED]


@pytest.mark.feature("words-outside-a-swarm-shared")
@pytest.mark.parametrize("flag", ["-p", "--print"])
def test_a_headless_run_under_his_sessions_name_shares_nothing(started: Callable[..., None], flag: str) -> None:
    started(flag)
    _said("Summarise this text")
    _said("Summarise the next text")
    assert _shared() == []


@pytest.mark.feature("words-outside-a-swarm-shared")
@pytest.mark.parametrize(("variable", "value"), [("AGENTIHOOKS_WORKER_RUN", "1"), ("AGENTIHOOKS_QUICK_SEAT", "eng-1")])
def test_a_worker_run_and_a_crew_seat_of_a_quick_swarm_share_nothing(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    started()
    monkeypatch.setenv(variable, value)
    _said("Write a short handoff and stop")
    assert _shared() == []


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_his_words_to_a_quick_master_reach_the_shared_store(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    started()
    monkeypatch.setenv("AGENTIHOOKS_QUICK_SEAT", "master")
    _said(TYPED)
    assert _shared() == [TYPED]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_cron_text_and_a_delivery_are_not_shared(started: Callable[..., None]) -> None:
    from hooks.context import scheduled_prompts

    started()
    cron = {"session_id": "s1", "tool_name": "CronCreate", "tool_input": {"prompt": "Check the lab"}}
    assert scheduled_prompts.record(cron)
    for text in ("Check the lab", "<task-notification> done", '<channel source="inbox"> do it'):
        _said(text)
    assert _shared() == []


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_words_kept_before_stay_local(started: Callable[..., None]) -> None:
    started()
    operator_words.record(NAME, "a text of an agent kept long ago", now=100)
    _said(TYPED)
    assert _shared() == [TYPED]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_secret_never_reaches_the_shared_store(started: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    started()
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    _said(f"use {key} for the backup")
    assert _shared() == ["use [REDACTED:aws_access_key] for the backup"]
    operator_words.record("master@a1-1", f"use {key} there", swarm="demo")
    assert _shared("master@a1-1") == ["use [REDACTED:aws_access_key] there"]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_shared_words_with_no_swarm_back_no_quote_on_another_machine(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started()
    _said(TYPED)
    assert operator_words.matching(NAME, "nothing moves") == TYPED
    monkeypatch.setattr(operator_words, "_dir", lambda: tmp_path / "elsewhere")
    assert _shared() == [TYPED]
    assert operator_words.matching(NAME, "nothing moves") == ""


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_shared_store_keeps_only_the_newest_words_of_a_session_with_no_swarm(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(operator_words, "KEPT_OUTSIDE", 2)
    started()
    operator_words.record(NAME, "words of a swarm", now=1, swarm="demo")
    for text in ("first", "second", "third"):
        _said(text)
    assert _shared() == ["words of a swarm", "second", "third"]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_store_that_was_away_gets_his_words_later(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    started()
    with monkeypatch.context() as away:
        away.setattr(operator_words, "_shared", lambda: None)
        _said(TYPED)
    operator_words.recorded("*")
    assert _shared() == [TYPED]


@pytest.fixture
def no_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """A session outside a swarm: it knows that his words are kept on the bus and has no settings of a bus."""
    for name in ("AGENTIHOOKS_BUS", "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS_CREDENTIALS", "AGENTIHOOKS_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BUS_BUCKETS", operator_words.BUCKET)
    monkeypatch.setattr(operator_words, "_SHARED", [])


@pytest.mark.feature("words-outside-a-swarm-shared")
@pytest.mark.usefixtures("no_bus")
def test_a_session_with_no_bus_shares_through_the_saved_settings_of_the_root_hive(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests.events import nats_server

    with nats_server.running(tmp_path / "jetstream") as url:
        saved = Path.home() / ".agentihooks" / "root-bus" / "bus.env"
        saved.parent.mkdir(parents=True)
        saved.write_text(f"AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={url}\n")
        started()
        _said(TYPED)
        monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
        monkeypatch.setenv("AGENTIHOOKS_BUS_URL", url)
        operator_words._SHARED.clear()
        assert _shared() == [TYPED]
        operator_words._SHARED.clear()


@pytest.mark.feature("words-outside-a-swarm-shared")
@pytest.mark.usefixtures("no_bus")
@pytest.mark.parametrize("settings", ["", "AGENTIHOOKS_BUS=memory\n"])
def test_words_wait_on_the_machine_while_no_bus_is_known(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch, settings: str
) -> None:
    saved = Path.home() / ".agentihooks" / "root-bus" / "bus.env"
    saved.parent.mkdir(parents=True)
    saved.write_text(settings)
    started()
    _said(TYPED)
    reached = memory.open_bus(memory.BusConfig()).state(operator_words.BUCKET)
    monkeypatch.setattr(operator_words, "_SHARED", [reached])
    operator_words.recorded("*")
    assert _shared() == [TYPED]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_words_a_session_with_no_bus_marked_as_sent_are_sent_once_more(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    started()
    _said(TYPED)
    with operator_words._store() as connection:
        connection.execute("PRAGMA user_version = 0")
    for expected in ([TYPED], []):
        reached = memory.open_bus(memory.BusConfig()).state(operator_words.BUCKET)
        monkeypatch.setattr(operator_words, "_SHARED", [reached])
        operator_words.recorded("*")
        assert _shared() == expected


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_word_that_is_also_an_option_of_the_launch_is_still_his(started: Callable[..., None]) -> None:
    started("--model", "opus", "--", LAUNCH)
    _said("opus")
    assert _shared() == ["opus"]


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_a_failure_to_tell_whose_words_they_are_keeps_them_on_this_machine(
    started: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(environ: object) -> None:
        raise ValueError("the registry of the quick swarms is unreadable")

    started()
    monkeypatch.setattr("scripts.quick.member.find", broken)
    _said(TYPED)
    assert _shared() == []
    assert operator_words.matching(NAME, "nothing moves") == TYPED
