"""A reply queued while the message store is away reaches its reader, or its sender is told that it did not."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import queued_reply_told
from scripts.hive import auth
from scripts.inbox import channel, cli, outbox
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_outbox import Outage, lost

pytestmark = pytest.mark.unit
TRIES = 10


class Desk:
    """Bob's host: its queue, the store it replays into and a clock the test moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.live = {"sess-a": {"name": "alice"}, "sess-b": {"name": "bob"}}
        self.clock = 1_000.0
        monkeypatch.setattr(cli, "registered_name", lambda: "")
        monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **_: self.live)
        monkeypatch.setattr(outbox, "time", SimpleNamespace(time=lambda: self.clock))
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "bob")
        self.outage: Any = Outage(monkeypatch)
        self.redis: Any = self.outage.redis
        self.store = InboxStore(self.redis)

    def reply_while_away(self, item: str, text: str = "on it", to: str = "") -> str:
        """Bob's reply, queued by a store that does not answer; the id it is queued under."""
        args = {"id": item, "text": text, "fyi": False} | ({"to": to} if to else {})
        entry = outbox.record("reply", "bob", args)
        outbox.append(entry)
        return entry["item"]

    def replay(self, times: int = 1, apart: float = 60) -> outbox.Report:
        report = outbox.Report()
        for _ in range(times):
            self.clock += apart
            report = outbox.flush(self.store)
        return report

    def hide(self, item: str) -> dict[str, str]:
        key = self.store.key("item", item)
        row = self.redis.hgetall(key)
        self.redis.delete(key)
        return row

    def got(self, address: str) -> list[Item]:
        return self.store.inbox(address)


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    return Desk(monkeypatch)


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_that_landed_on_the_readers_hive_before_the_answer_was_lost_is_known_as_delivered(
    desk: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    swarm = RedisStore(desk.redis)
    swarm.create(SwarmConfig("sw", "agentihooks", 1, 0))
    desk.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    desk.redis.sadd(auth.INDEX, "m1")
    reader = swarm.next_name("sw", "eng")
    swarm.start_execution("sw", AgentRecord(reader, "eng", "t1", seat="eng-1@sw", hive="m1"))
    asked = desk.store.send(reader, "bob", "can you review")
    desk.outage.failures = ["after"]
    assert cli.main(["reply", asked.id, "on it"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["state"] == "queued"

    report = desk.replay()

    assert (report.rejected, lines(outbox.path()), outbox.skipped_path().exists()) == ([], [], False)
    member = InboxStore(desk.redis, world="m1")
    assert [(item.id, item.text) for item in member.inbox(reader)] == [(answer["id"], "on it")]
    assert desk.store.get(asked.id).reason == f"done: replied with message {answer['id']}"
    assert desk.got("bob") == [desk.store.get(asked.id)]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_waits_for_its_message_while_the_store_comes_back_and_holds_nobody(
    desk: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = desk.store.send("alice", "bob", "can you review")
    row = desk.hide(asked.id)
    answer = desk.reply_while_away(asked.id)
    outbox.append(outbox.record("send", "bob", {"address": "alice", "text": "behind it", "fyi": False}))

    report = desk.replay()

    assert (len(report.applied), report.rejected) == (1, [])
    assert [item.text for item in desk.got("alice")] == ["behind it"]
    assert [entry["item"] for entry in lines(outbox.path())] == [answer]
    assert outbox.status() == {"queued": 1, "retrying": 1, "set_aside": 0}
    capsys.readouterr()
    assert cli.main(["send", "alice", "sent live"]) == 0
    sent = capsys.readouterr()
    assert (json.loads(sent.out)["state"], sent.err) == ("pending", "")

    assert desk.replay(TRIES - 2).rejected == []
    desk.redis.hset(desk.store.key("item", asked.id), mapping=row)
    assert desk.replay().applied == [answer]
    assert desk.replay().applied == []
    assert [(item.id, item.text) for item in desk.got("alice") if item.ref] == [(answer, "on it")]
    assert outbox.status() == {"queued": 0, "retrying": 0, "set_aside": 0}


@pytest.mark.feature("inbox-outbox-missing-message")
def test_only_tries_a_minute_apart_count_so_neither_a_busy_host_nor_a_long_outage_uses_them_up(desk: Desk) -> None:
    answer = desk.reply_while_away("nosuchitem")
    desk.replay()
    desk.replay(TRIES * 3, apart=1)
    desk.replay(TRIES - 2, apart=7200)
    assert [entry["item"] for entry in lines(outbox.path())] == [answer]
    assert desk.replay().rejected == [(answer, "no message nosuchitem")]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_damaged_count_of_tries_starts_again_and_stops_no_replay(desk: Desk) -> None:
    answer = desk.reply_while_away("nosuchitem")
    desk.replay()
    (outbox.home() / "inbox-outbox.missing.json").write_text("{cut")
    assert desk.replay(TRIES - 1).rejected == []
    assert desk.replay().rejected == [(answer, "no message nosuchitem")]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_the_text_of_a_reply_given_up_goes_once_to_the_reader_its_record_names(desk: Desk) -> None:
    answer = desk.reply_while_away("nosuchitem", "the build is green", to="alice")
    kept = outbox.path().read_text()

    assert desk.replay(TRIES - 1).applied == []
    assert desk.got("alice") == []
    assert desk.replay().applied == [answer]

    outbox.path().write_text(kept)
    desk.replay(TRIES)
    assert [(item.id, item.sender, item.text) for item in desk.got("alice")] == [(answer, "bob", "the build is green")]
    assert (desk.got("bob"), lines(outbox.path()), outbox.skipped_path().exists()) == ([], [], False)


@pytest.mark.feature("inbox-outbox-missing-message")
@pytest.mark.parametrize("to", ["", "nobody"])
def test_the_sender_of_a_reply_given_up_is_told_once_what_was_lost_when_no_reader_can_be_reached(
    desk: Desk, to: str
) -> None:
    answer = desk.reply_while_away("nosuchitem", "the build is green", to=to)
    kept = outbox.path().read_text()

    assert desk.replay(TRIES - 1).rejected == []
    assert desk.got("bob") == []
    assert [item for item, _ in desk.replay().rejected] == [answer]

    outbox.path().write_text(kept)
    desk.replay(TRIES)
    [told] = desk.got("bob")
    assert (told.sender, told.state) == ("swarm", "pending")
    assert "nosuchitem" in told.text and "the build is green" in told.text
    assert [json.loads(entry["line"])["item"] for entry in lines(outbox.skipped_path())] == [answer, answer]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_to_a_reader_the_store_does_not_know_waits_until_it_does(desk: Desk) -> None:
    asked = desk.store.send("carol", "bob", "can you review")
    answer = desk.reply_while_away(asked.id)
    assert desk.replay(TRIES - 1).rejected == []
    desk.live["sess-c"] = {"name": "carol"}
    assert desk.replay().applied == [answer]
    assert [item.id for item in desk.got("carol")] == [answer]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_refused_by_a_rule_is_set_aside_at_once_and_its_sender_told(desk: Desk) -> None:
    asked = desk.store.send("alice", "bob", "can you review")
    desk.store.close(asked.id, "alice", "cancel", "no longer needed")
    answer = desk.reply_while_away(asked.id, "looks good")
    reason = f"message {asked.id} is closed: cancelled: no longer needed"
    assert desk.replay().rejected == [(answer, reason)]
    [told] = [item for item in desk.got("bob") if item.sender == "swarm"]
    assert reason in told.text and "looks good" in told.text


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_that_landed_is_never_called_lost_though_its_message_was_closed_by_another(
    desk: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = desk.store.send("alice", "bob", "can you review")
    desk.outage.failures = ["after"]
    assert cli.main(["reply", asked.id, "on it"]) == 0
    answer = json.loads(capsys.readouterr().out)["id"]
    desk.store.close(asked.id, "alice", "cancel", "no longer needed")

    report = desk.replay()

    assert (report.already, report.rejected, lines(outbox.path())) == ([answer], [], [])
    assert [item.id for item in desk.got("alice")] == [answer]
    assert [item.sender for item in desk.got("bob")] == ["alice"]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_reply_that_keeps_failing_unexpectedly_tells_its_sender_when_it_is_set_aside(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("disk gone")

    desk.reply_while_away("anything", "the build is green")
    monkeypatch.setitem(cli.APPLY, "reply", broken)
    desk.replay(outbox.DEFAULT_ATTEMPTS)
    [told] = desk.got("bob")
    assert "disk gone" in told.text and "the build is green" in told.text


@pytest.mark.feature("inbox-outbox-missing-message")
def test_a_store_lost_while_the_sender_is_told_keeps_the_reply_for_the_next_replay(desk: Desk) -> None:
    answer = desk.reply_while_away("nosuchitem")
    desk.replay(TRIES - 1)
    desk.outage.failures = ["before"]
    assert desk.replay().rejected == []
    assert [entry["item"] for entry in lines(outbox.path())] == [answer]
    assert [item for item, _ in desk.replay().rejected] == [answer]
    assert len(desk.got("bob")) == 1


@pytest.mark.feature("inbox-outbox-missing-message")
def test_an_error_while_the_sender_is_told_holds_no_other_record(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    answer = desk.reply_while_away("nosuchitem")
    outbox.append(outbox.record("send", "bob", {"address": "alice", "text": "behind it", "fyi": False}))
    monkeypatch.setenv("AGENTIHOOKS_INBOX_OUTBOX_MISSING_TRIES", "1")
    send = InboxStore.send

    def broken(store: InboxStore, sender: str, *args: Any, **rest: Any) -> Item:
        if sender == "swarm":
            raise RuntimeError("disk gone")
        return send(store, sender, *args, **rest)

    monkeypatch.setattr(InboxStore, "send", broken)
    [(item, reason)] = desk.replay().rejected
    assert item == answer and "its sender could not be told: RuntimeError: disk gone" in reason
    assert [item.text for item in desk.got("alice")] == ["behind it"]


@pytest.mark.feature("inbox-outbox-missing-message")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.usefixtures("mcp_sdk")
def test_a_reply_the_channel_queues_names_the_sender_of_the_item_it_showed(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    class Session:
        async def send(self, message: object) -> None:
            assert message

    pushed = channel.Pushed()
    asked = desk.store.send("alice", "bob", "can you review")
    anyio.run(channel._deliver, desk.store, "bob", Session(), pushed)  # pyright: ignore[reportPrivateUsage]

    def away(*_: object, **__: object) -> None:
        raise lost("no answer")

    monkeypatch.setattr(InboxStore, "reply", away)
    assert channel.answer(desk.store, "bob", asked.id, "on it", pushed.senders[asked.id]).startswith("queued as")
    assert [entry["args"] for entry in lines(outbox.path())] == [
        {"id": asked.id, "text": "on it", "fyi": False, "to": "alice"}
    ]


@pytest.mark.feature("inbox-outbox-missing-message")
def test_the_registered_check_passes_on_the_replay_as_it_is() -> None:
    assert fresh_proof.CHECKS["queued-reply-told"] is queued_reply_told.told
    assert queued_reply_told.told() is True


@pytest.mark.feature("inbox-outbox-missing-message")
def test_the_check_fails_once_a_landed_reply_is_looked_for_in_one_store_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def own_store_alone(store: InboxStore, item_id: str) -> Item:
        return store.get(item_id)

    monkeypatch.setattr(InboxStore, "locate_anywhere", own_store_alone)
    assert queued_reply_told.told() is False


@pytest.mark.feature("inbox-outbox-missing-message")
@pytest.mark.parametrize("step", ["_passed_on", "_tell_sender"])
def test_the_check_fails_once_a_lost_reply_reaches_neither_end(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    def silent(*_: object) -> bool:
        return False

    monkeypatch.setattr(outbox, step, silent)
    assert queued_reply_told.told() is False
