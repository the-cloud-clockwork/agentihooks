import argparse
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.context import broadcast, inbox_delivery
from scripts import install
from scripts.events.redis_state import RedisStateStore
from scripts.inbox import cli, outbox
from scripts.inbox.store import InboxStore, Item
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import BroadcastSlot
from tests.mcp_doubles import served
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

PLAIN = "plain-session-id"
NAMED = "named-session-id"
NAME = "solo-canary"
HELPER = "helper-agent-id"


@pytest.fixture
def inbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> InboxStore:
    store = InboxStore(StoreDouble())
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(inbox_delivery, "connect", lambda env: store)
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: 0)
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: tmp_path / "active-sessions.json")
    for name in ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    return store


def _register(monkeypatch: pytest.MonkeyPatch, session: str, channels: list[str], pid: int, **fields: Any) -> None:
    monkeypatch.setattr(broadcast, "BASE_CHANNELS", channels)
    broadcast.register_session(session, pid, str(Path.cwd()), "opus", **fields)


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch, inbox: InboxStore) -> InboxStore:
    parent = os.getpid()
    _register(monkeypatch, PLAIN, ["brain"], parent)
    _register(monkeypatch, NAMED, ["deploy"], os.getppid(), name=NAME)
    _register(monkeypatch, HELPER, ["brain", "deploy"], parent, supersede=False)
    return inbox


def _broadcast(*words: str, **options: Any) -> None:
    given = {"severity": "info", "ttl": None, **options}
    install._cmd_broadcast(argparse.Namespace(message=list(words), **given))


def _publish(channel: str, text: str) -> None:
    install._cmd_channel(
        argparse.Namespace(action="publish", channel_name=channel, chan_message=[text], ttl=None, severity="info")
    )


@pytest.mark.feature("emit-through-inbox")
def test_a_broadcast_is_read_in_the_inbox_of_every_live_session(sessions: InboxStore) -> None:
    _broadcast("deploy", "freeze")

    plain = inbox_delivery.pending_context(PLAIN, {})
    named = inbox_delivery.pending_context(NAMED, {"AGENTIHOOKS_AGENT_NAME": NAME})
    assert "from broadcast ===\ndeploy freeze\n" in plain
    assert "from broadcast ===\ndeploy freeze\n" in named


@pytest.mark.feature("emit-through-inbox")
def test_a_broadcast_leaves_no_text_for_a_hook_to_inject(sessions: InboxStore) -> None:
    _broadcast("deploy", "freeze")

    assert not Path(config.BROADCAST_FILE).exists()


@pytest.mark.feature("emit-through-inbox")
def test_a_sub_agent_gets_no_item_since_it_reads_no_inbox(sessions: InboxStore) -> None:
    _broadcast("deploy", "freeze")

    assert sessions.mailbox(HELPER) == []


@pytest.mark.feature("emit-through-inbox")
def test_a_channel_message_reaches_only_the_sessions_that_listen(sessions: InboxStore) -> None:
    _publish("deploy", "roll out paused")

    assert [item.text for item in sessions.mailbox(NAME)] == ["roll out paused"]
    assert sessions.mailbox(PLAIN) == []


@pytest.mark.feature("emit-through-inbox")
def test_a_wildcard_session_hears_every_channel(monkeypatch: pytest.MonkeyPatch, inbox: InboxStore) -> None:
    _register(monkeypatch, PLAIN, ["*"], os.getpid())
    _publish("deploy", "roll out paused")

    assert [item.text for item in inbox.mailbox(PLAIN)] == ["roll out paused"]


def test_the_sender_gets_no_copy_of_its_own_message(monkeypatch: pytest.MonkeyPatch, sessions: InboxStore) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    _broadcast("deploy", "freeze")

    assert sessions.mailbox(NAME) == []
    assert [item.sender for item in sessions.mailbox(PLAIN)] == [NAME]


@pytest.mark.parametrize(("agent", "expected"), [(NAME, NAME), ("", cli.BROADCAST)])
def test_emit_hands_the_name_of_its_caller_to_the_command_it_runs(
    monkeypatch: pytest.MonkeyPatch, inbox: InboxStore, agent: str, expected: str
) -> None:
    ran: list[dict[str, str]] = []

    def run(command: list[str], *, env: dict[str, str], **options: Any) -> subprocess.CompletedProcess[str]:
        ran.append(env)
        return subprocess.CompletedProcess(command, 0, "sent")

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent)
    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    _broadcast("emit", "deploy", "freeze")

    assert [env["AGENTIHOOKS_AGENT_NAME"] for env in ran] == [expected]


def test_the_severity_and_the_end_time_are_in_the_text(sessions: InboxStore) -> None:
    _broadcast("deploy", "freeze", severity="critical", ttl="2h")

    (item,) = sessions.mailbox(PLAIN)
    assert item.text.startswith("[CRITICAL] deploy freeze\nValid until ")
    assert item.fyi is True


def test_the_command_names_whom_it_reached_and_whom_it_cannot(
    sessions: InboxStore, capsys: pytest.CaptureFixture[str]
) -> None:
    _broadcast("deploy", "freeze")

    said = capsys.readouterr().out
    assert "Sent to the inbox of 2 sessions" in said
    assert "Sessions on other hosts are not reached" in said


def test_a_message_nobody_hears_is_an_error(sessions: InboxStore, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as ended:
        _publish("nobody-listens", "hello")

    assert ended.value.code == 1
    assert "no live session" in capsys.readouterr().err


@pytest.fixture
def publish(monkeypatch: pytest.MonkeyPatch, sessions: InboxStore) -> Callable[..., dict[str, Any]]:
    from hooks.mcp import build_server

    monkeypatch.setenv("MCP_CATEGORIES", "all")
    tool = served(build_server())["channel_publish"]
    return lambda *given, **options: json.loads(tool(*given, **options))


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("emit-through-inbox")
def test_the_channel_tool_puts_its_message_in_the_inbox_of_who_listens(
    sessions: InboxStore, publish: Callable[..., dict[str, Any]]
) -> None:
    answer = publish("deploy", "roll out paused", severity="alert", ttl_seconds=0)

    assert (answer["success"], answer["sent"]) == (True, [NAME])
    assert [item.text for item in sessions.mailbox(NAME)] == ["[ALERT] roll out paused"]
    assert not Path(config.BROADCAST_FILE).exists()


@pytest.mark.xdist_group("mcp-sdk")
def test_the_channel_tool_says_when_nobody_listens(publish: Callable[..., dict[str, Any]]) -> None:
    answer = publish("nobody-listens", "hello")

    assert answer["success"] is False
    assert "no live session" in answer["error"]


def test_a_worker_run_gets_no_item_since_it_is_shown_none(monkeypatch: pytest.MonkeyPatch, inbox: InboxStore) -> None:
    monkeypatch.setenv("AGENTIHOOKS_WORKER_RUN", "1")
    _register(monkeypatch, NAMED, ["*"], os.getppid(), name=NAME)
    monkeypatch.delenv("AGENTIHOOKS_WORKER_RUN")
    _register(monkeypatch, PLAIN, ["*"], os.getpid())
    _broadcast("deploy", "freeze")

    assert inbox.mailbox(NAME) == []
    assert len(inbox.mailbox(PLAIN)) == 1


def test_a_send_that_stops_half_way_names_both_sides(
    monkeypatch: pytest.MonkeyPatch, sessions: InboxStore, capsys: pytest.CaptureFixture[str]
) -> None:
    post = outbox.post

    def full_for_the_named_one(store: InboxStore, message: outbox.Post) -> Item | None:
        if message.address == NAME:
            raise outbox.OutboxFull("the local outbox is full")
        return post(store, message)

    monkeypatch.setattr(outbox, "post", full_for_the_named_one)
    with pytest.raises(SystemExit) as ended:
        _broadcast("deploy", "freeze")

    said = capsys.readouterr()
    assert ended.value.code == 1
    assert f"Sent to the inbox of 1 session: {PLAIN}" in said.out
    assert f"Failed for 1 session: {NAME} (the local outbox is full)" in said.err


def _fleet_timer(redis: StoreDouble, channel: str | None, owner: str) -> Scheduler:
    scheduler = Scheduler(RedisStateStore(redis, "scheduler"), machine="proof")
    timer = scheduler.timer(owner=owner, at=100, payload="fleet notice", now=90)
    timer.timeout.connect(BroadcastSlot(channel))
    timer.start(now=100)
    return scheduler


@pytest.mark.feature("emit-through-inbox")
@pytest.mark.parametrize(("channel", "expected"), [(None, {PLAIN, NAME}), ("deploy", {NAME})])
def test_a_fleet_timer_reaches_the_inbox_of_who_listens_its_owner_too(
    sessions: InboxStore, channel: str | None, expected: set[str]
) -> None:
    assert _fleet_timer(sessions.redis, channel, NAME).run_due(now=100) == 1

    reached = {name: [item.text for item in sessions.mailbox(name)] for name in (PLAIN, NAME)}
    assert reached == {name: ["fleet notice"] if name in expected else [] for name in (PLAIN, NAME)}
    assert not Path(config.BROADCAST_FILE).exists()


def test_a_fleet_timer_that_runs_again_after_a_crash_sends_no_second_item(
    monkeypatch: pytest.MonkeyPatch, sessions: InboxStore
) -> None:
    deliver = BroadcastSlot.deliver

    def crash_after_the_send(self: BroadcastSlot, *given: Any) -> None:
        deliver(self, *given)
        raise RuntimeError("runner died after the send")

    scheduler = _fleet_timer(sessions.redis, None, "operator-shell")
    with monkeypatch.context() as fault:
        fault.setattr(BroadcastSlot, "deliver", crash_after_the_send)
        scheduler.run_due(now=100)
    Scheduler(RedisStateStore(sessions.redis, "scheduler"), machine="proof").run_due(now=110)

    assert len(sessions.mailbox(PLAIN)) == 1


def test_a_fleet_timer_with_no_live_session_is_done(inbox: InboxStore) -> None:
    scheduler = _fleet_timer(inbox.redis, None, "operator-shell")
    scheduler.run_due(now=100)

    assert [entry["state"] for entry in scheduler.records()] == ["fired"]
