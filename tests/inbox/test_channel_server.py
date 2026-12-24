import contextlib
import json
import os
import queue
import re
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn
from unittest import mock

import pytest
from redis._parsers.encoders import Encoder

from scripts import claude_trust
from scripts.inbox import channel
from scripts.inbox.store import NOTIFY, InboxError, Item

pytestmark = pytest.mark.xdist_group("mcp-sdk")


class FakePubSub:
    def __init__(self):
        self.notes, self.channels = queue.Queue(), []
        self.closed = False

    def subscribe(self, name):
        self.channels.append(name)
        self.notes.put({"type": "subscribe", "data": 1})

    def publish(self, name, data):
        if name in self.channels:
            self.notes.put({"type": "message", "data": data})

    def get_message(self, timeout):
        try:
            return self.notes.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.closed = True


class FakeStore:
    """The inbox calls the channel server makes, in memory; the Redis store itself is covered in test_realtime."""

    def __init__(self):
        self.items, self.subs = {}, []
        self.redis = SimpleNamespace(pubsub=self._pubsub, publish=self._publish)

    def _pubsub(self):
        self.subs.append(FakePubSub())
        return self.subs[-1]

    def _publish(self, name, data):
        Encoder("utf-8", "strict", False).encode(data)
        for sub in self.subs:
            sub.publish(name, data)

    def send(self, sender, address, text, notify=True):
        at = time.time_ns() // 1_000_000
        item = Item(f"m{len(self.items) + 1}", sender, address, text, "pending", at, at)
        self.items[item.id] = item
        for sub in self.subs if notify else ():
            sub.publish(NOTIFY, address)
        return item

    def get(self, item_id):
        return self.items[item_id]

    def inbox(self, address):
        return [i for i in self.items.values() if i.address == address]

    def pending_mail(self, me):
        return [i for i in self.inbox(me) if i.state == "pending"]

    def redeliver(self, now, window):
        return []

    def deliver(self, item_id, me):
        if self.items[item_id].state != "pending":
            return None
        self.items[item_id] = replace(self.items[item_id], state="delivered")
        return self.items[item_id]

    def reply(self, item_id, replier, text, answer_id=""):
        item = self.items[item_id]
        if item.address != replier:
            raise InboxError(f"message {item_id} belongs to {item.address}, not {replier}")
        answer = self.send(replier, item.sender, text)
        self.items[item_id] = replace(item, state="done")
        return answer


INSTRUCTIONS = (
    'Inbox items for bob arrive as <channel source="inbox" item_id="..." sender="..." sent_at_ms="...">. '
    "Act on the text. Answer one with the reply tool, passing item_id from the tag; close one that needs no "
    "answer with agentihooks msg close <item_id> done."
)
TOOL = {
    "name": "reply",
    "description": "Answer an inbox item: sends the text to its sender and closes the item done",
    "inputSchema": {
        "type": "object",
        "properties": {"item_id": {"type": "string"}, "text": {"type": "string"}},
        "required": ["item_id", "text"],
    },
}


@pytest.fixture
def store():
    return FakeStore()


def _message(**fields):
    import mcp.types as types
    from mcp.shared.message import SessionMessage

    return SessionMessage(types.jsonrpc_message_adapter.validate_python({"jsonrpc": "2.0", **fields}))


def _dumped(sent):
    return sent.message.model_dump(by_alias=True, exclude_none=True)


INITIALIZE = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}


def session(store, scenario, active=None, feed=None):
    """Run the channel server for bob over memory streams; scenario(send, receive) drives it as Claude would."""
    import anyio

    async def drive():
        to_server, server_in = anyio.create_memory_object_stream(50)
        server_out, from_server = anyio.create_memory_object_stream(50)

        async def receive():
            got = await from_server.receive()
            return _dumped(got)

        async with anyio.create_task_group() as group:
            options = () if active is None else (active,)
            if feed is not None:
                options = (True if active is None else active, feed)
            group.start_soon(channel.run, store, "bob", server_in, server_out, *options)
            await to_server.send(_message(id=1, method="initialize", params=INITIALIZE))
            opened = await receive()
            await to_server.send(_message(method="notifications/initialized"))
            await to_server.send(_message(id=2, method="tools/list"))
            listed = await receive()
            result = await scenario(to_server.send, receive)
            group.cancel_scope.cancel()
        return opened, listed, result

    return anyio.run(drive)


def test_the_server_declares_the_channel_its_instructions_and_the_reply_tool(store, monkeypatch):
    monkeypatch.setattr(channel, "SETTLE_S", 0)

    async def nothing(send, receive):
        return None

    opened, listed, _ = session(store, nothing)
    assert opened["result"]["capabilities"]["experimental"] == {"claude/channel": {}}
    assert opened["result"]["serverInfo"]["name"] == "inbox"
    assert opened["result"]["instructions"] == INSTRUCTIONS
    assert listed["result"] == {"tools": [TOOL]}


@pytest.mark.feature("inbox-channel-handshake-only")
def test_a_client_that_probes_the_newer_protocol_first_still_gets_its_pushes(store, monkeypatch):
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    probe = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}

    async def drive():
        to_server, server_in = anyio.create_memory_object_stream(50)
        server_out, from_server = anyio.create_memory_object_stream(50)

        async def receive():
            return _dumped(await from_server.receive())

        async with anyio.create_task_group() as group:
            group.start_soon(channel.run, store, "bob", server_in, server_out)
            await to_server.send(_message(id=1, method="server/discover", params=probe))
            refused = await receive()
            await to_server.send(_message(id=2, method="initialize", params=INITIALIZE))
            opened = await receive()
            await to_server.send(_message(method="notifications/initialized"))
            await to_server.send(_message(id=3, method="tools/list"))
            await receive()
            item = store.send("alice", "bob", "hello")
            with anyio.fail_after(10):
                pushed = await receive()
            group.cancel_scope.cancel()
        return refused, opened, item, pushed

    refused, opened, item, pushed = anyio.run(drive)
    assert "error" in refused
    assert opened["result"]["protocolVersion"] == INITIALIZE["protocolVersion"]
    assert pushed == {"jsonrpc": "2.0", **channel.event(store.get(item.id))}


def _push_notified_item(store, monkeypatch, delay=0, notify=True):
    import anyio

    entered, notified = threading.Event(), threading.Event()
    real_get_message = FakePubSub.get_message

    def get_message(pubsub, timeout):
        if not pubsub.notes.empty():
            return real_get_message(pubsub, timeout)
        assert timeout == 3600
        entered.set()
        note = real_get_message(pubsub, 60)
        if note is not None and note["type"] == "message":
            notified.set()
        return note

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 3600)
    monkeypatch.setattr(FakePubSub, "get_message", get_message)

    async def scenario(send, receive):
        assert await anyio.to_thread.run_sync(lambda: entered.wait(30)), "session never entered the recheck wait"
        item = store.send("alice", "bob", "hello", notify=notify)
        with anyio.fail_after(10):
            pushed = await receive()
            assert notified.is_set(), "item arrived without interrupting the recheck wait"
            await send(
                _message(
                    id=3, method="tools/call", params={"name": "reply", "arguments": {"item_id": item.id, "text": "hi"}}
                )
            )
            return item, pushed, await receive()

    if delay:
        time.sleep(delay)
    _, _, (item, pushed, replied) = session(store, scenario)
    assert pushed == {"jsonrpc": "2.0", **channel.event(store.get(item.id))}
    [answer] = store.inbox("alice")
    assert replied["result"]["content"] == [
        {"type": "text", "text": f"sent to alice as message {answer.id}; message {item.id} is closed"}
    ]
    assert store.get(item.id).state == "done" and answer.text == "hi"


@pytest.mark.parametrize("delay", [0, 3])
def test_an_item_is_pushed_at_its_notify_and_answered_through_the_reply_tool(store, monkeypatch, delay):
    _push_notified_item(store, monkeypatch, delay=delay)


def test_notification_proof_rejects_a_missing_notify(store, monkeypatch):
    with pytest.raises(ExceptionGroup) as caught:
        _push_notified_item(store, monkeypatch, notify=False)
    assert len(caught.value.exceptions) == 1
    assert isinstance(caught.value.exceptions[0], TimeoutError)


def test_an_item_whose_notify_was_missed_arrives_at_the_next_recheck(store, monkeypatch):
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 0.3)

    async def scenario(send, receive):
        await anyio.sleep(0.2)
        item = store.send("alice", "bob", "quiet", notify=False)
        with anyio.fail_after(2):
            return item, await receive()

    _, _, (item, pushed) = session(store, scenario)
    assert pushed["params"]["meta"]["item_id"] == item.id


def test_items_waiting_before_the_session_opened_arrive_once_it_lists_its_tools(store, monkeypatch):
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    first = store.send("alice", "bob", "one")
    second = store.send("alice", "bob", "two")

    async def scenario(send, receive):
        with anyio.fail_after(2):
            return [(await receive())["params"]["meta"]["item_id"] for _ in range(2)]

    assert session(store, scenario)[2] == [first.id, second.id]


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_the_heartbeat_is_due_exactly_one_period_after_the_last(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(channel.time, "monotonic", lambda: 1000.0 + channel.HEARTBEAT_S)
    assert channel._heartbeat("bob", 1000.0, 3) == 1000.0 + channel.HEARTBEAT_S
    assert "push loop alive for bob; 3 items pushed" in capsys.readouterr().err


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_a_push_pass_that_raises_is_logged_and_a_later_item_is_still_pushed(
    store: FakeStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 0.2)
    monkeypatch.setattr(channel, "RETRY_FIRST_S", 0.1, raising=False)
    real_deliver, calls = channel._deliver, []

    async def failing_once(*args: Any) -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise ValueError("planted pass failure")
        await real_deliver(*args)

    monkeypatch.setattr(channel, "_deliver", failing_once)

    async def scenario(send: object, receive: Callable[[], Awaitable[dict[str, Any]]]) -> tuple[Item, dict[str, Any]]:
        item = store.send("alice", "bob", "after the failure")
        with anyio.fail_after(5):
            return item, await receive()

    _, _, (item, pushed) = session(store, scenario)
    assert pushed["params"]["meta"]["item_id"] == item.id
    logged = capsys.readouterr().err
    assert "inbox channel: push pass failed for bob" in logged
    assert "Traceback" in logged and "ValueError: planted pass failure" in logged


class BrokenStderr:
    def write(self, text: str) -> int:
        raise OSError("stderr closed")

    def flush(self) -> None:
        raise OSError("stderr closed")


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_a_failed_pass_with_a_broken_stderr_still_retries_and_pushes(
    store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 0.2)
    monkeypatch.setattr(channel, "RETRY_FIRST_S", 0.1, raising=False)
    monkeypatch.setattr(channel.sys, "stderr", BrokenStderr())
    real_deliver, calls = channel._deliver, []

    async def failing_once(*args: Any) -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise ValueError("planted pass failure")
        await real_deliver(*args)

    monkeypatch.setattr(channel, "_deliver", failing_once)

    async def scenario(send: object, receive: Callable[[], Awaitable[dict[str, Any]]]) -> tuple[Item, dict[str, Any]]:
        item = store.send("alice", "bob", "after the failure")
        with anyio.fail_after(5):
            return item, await receive()

    _, _, (item, pushed) = session(store, scenario)
    assert pushed["params"]["meta"]["item_id"] == item.id


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_the_push_loop_writes_a_heartbeat_on_stderr(
    store: FakeStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 0.1)
    monkeypatch.setattr(channel, "HEARTBEAT_S", 0.2, raising=False)

    async def scenario(send: object, receive: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        store.send("alice", "bob", "counted")
        with anyio.fail_after(5):
            await receive()
        await anyio.sleep(2.0)

    session(store, scenario)
    logged = capsys.readouterr().err.splitlines()
    beats = [line for line in logged if "push loop alive for bob" in line]
    assert len(beats) >= 2
    assert any(line.endswith("push loop alive for bob; 1 items pushed") for line in beats)
    assert "agentihooks inbox channel: push loop for bob waiting for the tools list" in logged


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_a_failed_subscription_close_is_logged_and_the_loop_goes_on(
    store: FakeStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 0.2)
    monkeypatch.setattr(channel, "RETRY_FIRST_S", 0.1)
    real_deliver, real_close, calls = channel._deliver, FakePubSub.close, []

    def refuse_close(pubsub: FakePubSub) -> NoReturn:
        monkeypatch.setattr(FakePubSub, "close", real_close)
        raise OSError("subscription gone")

    async def failing_once(*args: Any) -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            monkeypatch.setattr(FakePubSub, "close", refuse_close)
            raise ValueError("planted pass failure")
        await real_deliver(*args)

    monkeypatch.setattr(channel, "_deliver", failing_once)

    async def scenario(send: object, receive: Callable[[], Awaitable[dict[str, Any]]]) -> tuple[Item, dict[str, Any]]:
        item = store.send("alice", "bob", "after the failed close")
        with anyio.fail_after(5):
            return item, await receive()

    _, _, (item, pushed) = session(store, scenario)
    assert pushed["params"]["meta"]["item_id"] == item.id
    logged = capsys.readouterr().err
    assert "closing the inbox subscription failed" in logged and "OSError: subscription gone" in logged


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_a_failed_connect_is_logged_and_retried(
    store: FakeStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import anyio

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    attempts = []

    def connect() -> FakeStore:
        attempts.append(len(attempts))
        if len(attempts) == 1:
            raise ValueError("planted connect failure")
        return store

    monkeypatch.setattr(channel, "connect", connect)
    monkeypatch.setattr(channel, "feed_for", lambda found, me: None)

    async def scenario(send: object, receive: Callable[[], Awaitable[dict[str, Any]]]) -> tuple[Item, dict[str, Any]]:
        item = store.send("alice", "bob", "after the failed connect")
        with anyio.fail_after(5):
            return item, await receive()

    _, _, (item, pushed) = session(None, scenario)
    assert pushed["params"]["meta"]["item_id"] == item.id
    logged = capsys.readouterr().err
    assert "inbox connect failed for bob" in logged and "ValueError: planted connect failure" in logged


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_a_seat_feed_that_fails_to_bind_falls_back_to_the_redis_notify(
    store: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(found: FakeStore, me: str) -> NoReturn:
        raise RuntimeError("planted feed failure")

    monkeypatch.setattr(channel, "feed_for", broken)
    assert channel._feed(store, "bob") is None
    logged = capsys.readouterr().err
    assert "seat feed failed for bob" in logged and "RuntimeError: planted feed failure" in logged


def _close_idle_session(store, monkeypatch, delay=0, wake=True):
    import anyio

    entered, worker_stopped = threading.Event(), threading.Event()
    closed, close_requested = threading.Event(), threading.Event()
    outcomes = queue.Queue()
    real_get_message = FakePubSub.get_message

    def get_message(pubsub, timeout):
        if not pubsub.notes.empty():
            return real_get_message(pubsub, timeout)
        entered.set()
        try:
            assert timeout == 3600
            return real_get_message(pubsub, 60)
        finally:
            worker_stopped.set()

    async def idle(send, receive):
        await anyio.to_thread.run_sync(close_requested.wait)

    def drive():
        try:
            if delay:
                time.sleep(delay)
            session(store, idle)
            outcomes.put(None)
        except BaseException as error:
            outcomes.put(error)
        finally:
            closed.set()

    monkeypatch.setattr(channel, "SETTLE_S", 0)
    monkeypatch.setattr(channel, "RECHECK_S", 3600)
    monkeypatch.setattr(FakePubSub, "get_message", get_message)
    if not wake:
        monkeypatch.setattr(store.redis, "publish", lambda *args: None)
    driver = threading.Thread(target=drive)
    driver.start()
    try:
        assert entered.wait(30), "session never entered the recheck wait"
        close_requested.set()
        interrupted = closed.wait(10)
        stopped_on_close = worker_stopped.is_set()
    finally:
        close_requested.set()
        for pubsub in store.subs:
            pubsub.notes.put({"type": "message", "data": "cleanup"})
        driver.join(30)
    assert not driver.is_alive(), "session worker survived cleanup"
    assert worker_stopped.wait(30), "recheck worker survived cleanup"
    error = outcomes.get_nowait()
    if error is not None:
        raise error
    assert interrupted, "close did not interrupt the recheck wait"
    assert stopped_on_close, "recheck worker survived close"
    assert all(pubsub.closed for pubsub in store.subs), "close left a subscription open"


@pytest.mark.parametrize("delay", [0, 2.5], ids=["normal", "delayed-scheduling"])
def test_an_idle_session_waits_on_redis_and_closes_without_waiting_out_the_recheck(store, monkeypatch, delay):
    _close_idle_session(store, monkeypatch, delay)


def test_idle_close_proof_rejects_a_missing_close_wake(store, monkeypatch):
    with pytest.raises(AssertionError, match="close did not interrupt the recheck wait"):
        _close_idle_session(store, monkeypatch, wake=False)


def test_serve_runs_the_session_over_stdio(store, monkeypatch):
    import mcp.server.stdio

    seen = []

    @contextlib.asynccontextmanager
    async def stdio():
        yield "read", "write"

    async def run(*args):
        seen.append(args)

    monkeypatch.setattr(mcp.server.stdio, "stdio_server", stdio)
    monkeypatch.setattr(channel, "run", run)
    import anyio

    anyio.run(channel.serve, store, "bob")
    assert seen == [(store, "bob", "read", "write", True)]


def test_main_serves_this_sessions_identity(store, monkeypatch):
    import anyio

    ran = []
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "bob")
    monkeypatch.setattr(channel, "connect", lambda: store)
    monkeypatch.setattr(anyio, "run", lambda *args: ran.append(args))
    channel.main()
    assert ran == [(channel.serve, store, "bob")]


def test_main_without_identity_exits_with_the_reason(monkeypatch, capsys):
    def missing():
        raise InboxError("no session identity")

    monkeypatch.setattr(channel, "identity", missing)
    with pytest.raises(SystemExit) as stopped:
        channel.main()
    assert stopped.value.code == 1
    assert capsys.readouterr().err == "agentihooks inbox channel: no session identity\n"


def test_registered_server_without_channel_activation_never_claims_messages(monkeypatch):
    import anyio

    calls = []
    monkeypatch.setattr(channel, "identity", lambda: pytest.fail("dormant registration must not require an identity"))
    monkeypatch.setattr(channel, "connect", lambda: pytest.fail("an inactive channel must not connect to the inbox"))
    monkeypatch.setattr(anyio, "run", lambda serve, store, me, active: calls.append((serve, store, me, active)))
    channel.main(active=False)
    assert calls == [(channel.serve, None, "", False)]


@pytest.mark.parametrize("connected", [False, True])
def test_dormant_protocol_session_never_starts_delivery(store, monkeypatch, connected):
    import anyio

    monkeypatch.setattr(channel, "connect", lambda: pytest.fail("dormant registration must not reconnect"))

    async def pushed(*args):
        pytest.fail("dormant registration must not claim or push messages")

    async def idle(send, receive):
        with anyio.move_on_after(0.1) as timeout:
            await receive()
        return timeout.cancel_called

    monkeypatch.setattr(channel, "_push", pushed)
    opened, listed, idle_timeout = session(store if connected else None, idle, active=False)
    assert opened["result"]["serverInfo"]["name"] == "inbox"
    assert listed["result"]["tools"][0]["name"] == "reply"
    assert idle_timeout is True


def test_saved_registration_is_dormant_and_preserves_the_native_config(tmp_path, monkeypatch):
    import json

    from scripts import claude_trust

    environ = {"CLAUDE_CONFIG_DIR": str(tmp_path / "master")}
    channel.register(environ)
    config = tmp_path / "master" / ".claude.json"
    saved = json.loads(config.read_text())
    calls = []
    monkeypatch.setattr(channel, "main", lambda active=True: calls.append(active))
    exec(saved["mcpServers"]["inbox"]["args"][-1])
    assert calls == [False]
    saved["mcpServers"]["existing"] = {"command": "existing"}
    saved["hasCompletedOnboarding"] = True
    config.write_text(json.dumps(saved))
    config.chmod(0o600)
    monkeypatch.setattr(claude_trust, "_write", lambda *args: pytest.fail("current registration must not be rewritten"))
    channel.register(environ)
    assert json.loads(config.read_text()) == saved
    assert config.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("servers", [None, []])
def test_invalid_saved_registration_is_left_untouched_and_unlocks(tmp_path, servers):
    import json

    config = tmp_path / ".claude.json"
    text = json.dumps({"mcpServers": servers})
    config.write_text(text)
    with pytest.raises(ValueError, match="mcpServers is not a JSON object"):
        channel.register({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    assert config.read_text() == text
    assert not (tmp_path / ".claude.json.lock").exists()


def test_registration_waits_for_the_native_config_writer(tmp_path, monkeypatch):
    lock = tmp_path / ".claude.json.lock"
    lock.mkdir()
    waits = []

    def unlock(delay):
        waits.append(delay)
        lock.rmdir()

    monkeypatch.setattr(channel.time, "sleep", unlock)
    channel.register({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    assert waits == [0.1]
    assert (tmp_path / ".claude.json").is_file()
    assert not lock.exists()


def test_registration_times_out_without_changing_a_locked_native_config(tmp_path, monkeypatch):
    lock = tmp_path / ".claude.json.lock"
    lock.mkdir()
    clock = iter([0, 2, 3])
    waits = []
    monkeypatch.setattr(channel.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(channel.time, "sleep", waits.append)
    with pytest.raises(OSError, match="is held"):
        channel.register({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    assert waits == [0.1]
    assert lock.is_dir()
    assert not (tmp_path / ".claude.json").exists()


@pytest.mark.feature("inbox-channel-lock-reclaim")
def test_registration_reclaims_an_abandoned_native_config_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / ".claude.json.lock"
    lock.mkdir()
    abandoned = time.time() - claude_trust.STALE_LOCK_SECONDS - 1800
    os.utime(lock, (abandoned, abandoned))

    def must_not_wait(delay: float) -> NoReturn:
        pytest.fail("an abandoned lock must not be waited on")

    monkeypatch.setattr(channel.time, "sleep", must_not_wait)
    channel.register({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    assert "inbox" in json.loads((tmp_path / ".claude.json").read_text())["mcpServers"]
    assert not lock.exists()


@pytest.mark.feature("inbox-channel-lock-reclaim")
def test_registration_leaves_a_lock_inside_the_stale_bound_to_its_holder(tmp_path: Path) -> None:
    lock = tmp_path / ".claude.json.lock"
    lock.mkdir()
    recent = time.time() - claude_trust.STALE_LOCK_SECONDS + 5
    os.utime(lock, (recent, recent))
    reclaims: list[Path] = []
    original = claude_trust._reclaim

    def spy(path: Path) -> bool:
        reclaims.append(path)
        return original(path)

    with mock.patch.object(claude_trust, "_reclaim", spy), mock.patch.object(channel.time, "sleep"):
        with mock.patch.object(channel.time, "monotonic", side_effect=[0, 2, 3]):
            with pytest.raises(OSError, match=f"^{re.escape(str(lock))} is held$"):
                channel.register({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    assert reclaims == [lock, lock]
    assert lock.is_dir()
    assert not (tmp_path / ".claude.json").exists()
