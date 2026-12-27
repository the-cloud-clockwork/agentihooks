"""The sender of a queued send, close, say line or agent post that is refused on replay is told once what was lost, and
a repeated post finds its first copy on any hive."""

from typing import Any

import pytest

from scripts.feature_checks import queued_refusal_told
from scripts.hive import auth
from scripts.inbox import cli, outbox
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_outbox_missing import Desk

pytestmark = pytest.mark.unit
SLUG = "sw"


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    return Desk(monkeypatch)


def engineer(desk: Desk, hive: str = "") -> str:
    """The name of an engineer of a new swarm, run by the member hive when one is named."""
    swarm = RedisStore(desk.redis)
    swarm.create(SwarmConfig(SLUG, "agentihooks", 1, 0))
    if hive:
        desk.redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        desk.redis.sadd(auth.INDEX, hive)
    name = swarm.next_name(SLUG, "eng")
    swarm.start_execution(SLUG, AgentRecord(name, "eng", "t1", seat=f"eng-1@{SLUG}", hive=hive))
    return name


def queue(op: str, by: str, args: dict[str, Any], item: str = "") -> dict[str, Any]:
    entry = outbox.record(op, by, args, item)
    outbox.append(entry)
    return entry


def refused_twice(desk: Desk, entry: dict[str, Any]) -> tuple[str, list[Item]]:
    """The reason of a record refused on replay, and what waits at its sender once the same record replayed again."""
    kept = outbox.path().read_text()
    [(item, reason)] = desk.replay().rejected
    outbox.path().write_text(kept)
    assert [found for found, _ in desk.replay().rejected] == [item] == [entry["item"]]
    return reason, [told for told in desk.got(entry["by"]) if told.sender == cli.SWARM]


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_sender_of_a_refused_send_is_told_once_with_the_text(desk: Desk) -> None:
    entry = queue("send", "bob", {"address": "nobody", "text": "the build is green", "fyi": False})
    reason, [told] = refused_twice(desk, entry)
    assert reason.startswith("unknown inbox address nobody") and told.state == "pending"
    assert "message to nobody" in told.text and "the build is green" in told.text
    assert "unknown inbox address nobody" in told.text


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_sender_of_each_refused_close_of_one_message_is_told_which_close_was_lost(desk: Desk) -> None:
    asked = desk.store.send("alice", "bob", "can you review")
    desk.store.close(asked.id, "alice", "cancel", "no longer needed")
    for detail in ("landed on dev", "landed on main"):
        queue("close", "bob", {"kind": "done", "detail": detail}, asked.id)

    report = desk.replay()

    assert (report.already, [item for item, _ in report.rejected]) == ([], [asked.id, asked.id])
    told = [item.text for item in desk.got("bob") if item.sender == cli.SWARM]
    first, second = sorted(told, key=lambda text: "landed on main" in text)
    assert "landed on dev" in first and "landed on main" in second
    assert all(f"close of message {asked.id}" in text and "no longer needed" in text for text in (first, second))


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_sender_of_a_refused_say_line_is_told_once_with_the_text(desk: Desk) -> None:
    sender = engineer(desk)
    entry = queue("say", sender, {"slug": SLUG, "to": "ci", "text": "the build is green", "fyi": False})
    reason, [told] = refused_twice(desk, entry)
    assert "nobody in swarm" in reason and reason.split(";")[0] in told.text
    assert "say line to ci" in told.text and "the build is green" in told.text


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_agent_behind_a_refused_post_is_told_and_a_service_that_reads_no_inbox_is_not(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("disk gone")

    monkeypatch.setitem(cli.APPLY, "post", broken)
    monkeypatch.setenv(outbox.ATTEMPTS_ENV, "1")
    sender = engineer(desk)
    args = {"address": "alice", "text": "the build is green", "ref": "", "fyi": False, "task": ""}
    entry = queue("post", sender, args)
    _, [told] = refused_twice(desk, entry)
    assert "message to alice" in told.text and "disk gone" in told.text and "the build is green" in told.text

    queue("post", "scheduler", args)
    [(_, reason)] = desk.replay().rejected
    assert (reason, desk.got("scheduler")) == (f"RuntimeError: disk gone on 1 replays ({outbox.ATTEMPTS_ENV})", [])


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_a_send_that_landed_is_never_called_lost_though_its_reader_is_gone_since(desk: Desk) -> None:
    entry = outbox.record("send", "bob", {"address": "alice", "text": "on it", "fyi": False})
    outbox.append(entry)
    kept = outbox.path().read_text()
    assert desk.replay().applied == [entry["item"]]
    del desk.live["sess-a"]
    outbox.path().write_text(kept)

    report = desk.replay()

    assert (report.already, report.rejected, desk.got("bob")) == ([entry["item"]], [], [])


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_a_store_lost_while_the_sender_is_told_keeps_the_send_for_the_next_replay(desk: Desk) -> None:
    entry = queue("send", "bob", {"address": "nobody", "text": "the build is green", "fyi": False})
    desk.outage.failures = ["before"]
    assert desk.replay().rejected == []
    assert outbox.holds(entry["item"])
    assert [item for item, _ in desk.replay().rejected] == [entry["item"]]
    assert len(desk.got("bob")) == 1


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_a_repeated_post_answers_its_first_copy_from_the_hive_of_its_reader_and_writes_no_second(desk: Desk) -> None:
    reader = engineer(desk, hive="m1")
    notice = outbox.Post("ledger", reader, "please look", item="fixed")
    first = outbox.post(desk.store, notice)
    assert first is not None and first.id == "fixed"

    assert outbox.post(desk.store, notice) == first

    assert InboxStore(desk.redis, world="m1").inbox(reader) == [first]
    assert (desk.got(reader), outbox.waiting()) == ([], False)


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_a_post_queued_twice_under_one_id_tells_its_agent_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("disk gone")

    monkeypatch.setitem(cli.APPLY, "post", broken)
    monkeypatch.setenv(outbox.ATTEMPTS_ENV, "1")
    sender = engineer(desk)
    for text in ("first try", "second try"):
        queue("post", sender, {"address": "alice", "text": text, "ref": "", "fyi": False, "task": ""}, "fixed")
    assert len(desk.replay().rejected) == 2
    [told] = desk.got(sender)
    assert "first try" in told.text


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_registered_check_passes_on_the_replay_as_it_is() -> None:
    assert fresh_proof.CHECKS["queued-refusal-told"] is queued_refusal_told.told
    assert queued_refusal_told.told() is True


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_check_fails_once_the_sender_is_not_told(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*_: object) -> None:
        return None

    monkeypatch.setattr(outbox, "_tell_sender", silent)
    assert queued_refusal_told.told() is False


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_check_fails_once_a_repeated_post_reads_one_store_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def own_store_alone(store: InboxStore, item_id: str) -> Item:
        return store.get(item_id)

    monkeypatch.setattr(InboxStore, "locate_anywhere", own_store_alone)
    assert queued_refusal_told.told() is False


@pytest.mark.feature("inbox-outbox-refused-sender")
def test_the_check_fails_once_a_second_replay_tells_the_sender_again(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = iter(range(100))

    def fresh(*_: str) -> str:
        return str(next(ids))

    monkeypatch.setattr(outbox, "stable_id", fresh)
    assert queued_refusal_told.told() is False
