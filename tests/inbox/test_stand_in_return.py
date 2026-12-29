"""When a stand in ends, the crons, the open items and a status mail in flight go back to the front door pair, once."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import progress_email, quota_notice, seat_crons, store
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_v2 import stand_in
from tests.inbox.test_stand_in_mail import (
    BY_HAND,
    FRONT,
    HOME_SLAVE,
    ONE,
    SECOND,
    SECOND_SLAVE,
    SLAVE,
    SLAVE_TWO,
    SLUG,
    STANDING,
    T0,
    THIRD,
    THREE,
    TWO,
    WORKER,
    held,
    opened,
    swarm,  # noqa: F401
    waiting,
    without_slave_two,
)

pytestmark = pytest.mark.unit

LOCK_S = 15 * 60
FROM_FRONT = ("pending", "taken", "pooled")


def returning(swarm: RedisStore) -> None:  # noqa: F811
    record = stand_in.current(swarm.redis, SLUG)
    assert stand_in.mark_returning(swarm.redis, SLUG, record.epoch)


def close(swarm: RedisStore) -> None:  # noqa: F811
    record = stand_in.current(swarm.redis, SLUG)
    assert stand_in.close_record(swarm.redis, SLUG, record.epoch, 9)


@pytest.mark.feature("stand-in-return-mail")
@pytest.mark.parametrize("slave_two", [True, False])
def test_items_go_back_to_the_seat_they_came_from_and_those_of_master_two_stay(
    swarm: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    slave_two: bool,
) -> None:
    inbox = InboxStore(swarm.redis, session_id="acting")
    sent = {
        item.id: (item, FRONT if kind in FROM_FRONT else SLAVE) for kind, item in waiting(swarm, monkeypatch).items()
    }
    opened(swarm)
    if not slave_two:
        without_slave_two(swarm)
    stand_in.take_mail(swarm, SLUG)
    for sender, address, home in (
        ("operator", FRONT, FRONT),
        (WORKER, FRONT, FRONT),
        (THREE, SLAVE, SLAVE),
        (WORKER, HOME_SLAVE, SLAVE),
    ):
        item = inbox.send(sender, address, "sent while master two acted", ref="r1")
        sent[item.id] = (item, home)
    own = [inbox.send("operator", SECOND, "for master two itself"), inbox.send(TWO, SECOND_SLAVE, "for slave two")]
    stays = {item.id: inbox.get(item.id) for item in own}
    first = next(iter(sent))
    assert inbox.deliver(first, TWO) is not None
    before = {item_id: inbox.history(item_id) for item_id in sent}
    returning(swarm)

    assert sorted(stand_in.return_mail(swarm, SLUG) or []) == sorted(sent)
    for item_id, (item, home) in sent.items():
        back = inbox.get(item_id)
        assert (back.address, back.state) == (home, "pending")
        kept = ("id", "sender", "text", "ref", "created_at", "scheduler_cron")
        assert [getattr(back, field) for field in kept] == [getattr(item, field) for field in kept]
        assert inbox.history(item_id)[:-1] == before[item_id]
    assert {item_id: inbox.get(item_id) for item_id in stays} == stays

    placed = held(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    close(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    assert held(swarm) == placed


@pytest.mark.feature("stand-in-return-mail")
def test_nothing_moves_while_master_two_acts_or_with_no_stand_in(
    swarm: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting(swarm, monkeypatch)
    placed = held(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    assert held(swarm) == placed
    opened(swarm)
    stand_in.take_mail(swarm, SLUG)
    taken = held(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    assert held(swarm) == taken


@pytest.mark.feature("stand-in-return-mail")
def test_the_items_of_every_seat_that_stood_in_go_back(swarm: RedisStore) -> None:  # noqa: F811
    inbox = InboxStore(swarm.redis)
    opened(swarm)
    at_two = inbox.send("operator", FRONT, "while master two acted")
    assert stand_in.pass_on(swarm.redis, SLUG, 1, stand_in.Candidate(THIRD, "third"), 2)
    at_three = inbox.send("operator", SLAVE, "while master three acted")
    assert (at_two.address, at_three.address) == (SECOND, THIRD)
    returning(swarm)
    assert sorted(stand_in.return_mail(swarm, SLUG) or []) == sorted([at_two.id, at_three.id])
    assert held(swarm) == {FRONT: [at_two.id], SLAVE: [at_three.id]}


@pytest.mark.feature("stand-in-return-mail")
def test_an_item_sent_between_the_return_and_the_close_goes_back_after_the_close(
    swarm: RedisStore,  # noqa: F811
) -> None:
    opened(swarm)
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    late = InboxStore(swarm.redis).send("operator", FRONT, "a late question")
    assert late.address == SECOND
    close(swarm)
    assert stand_in.return_mail(swarm, SLUG) == [late.id]
    assert held(swarm) == {FRONT: [late.id]}


@pytest.mark.feature("stand-in-return-mail")
def test_an_item_the_front_door_gives_to_master_two_after_the_return_stays_there(
    swarm: RedisStore,  # noqa: F811
) -> None:
    inbox = InboxStore(swarm.redis)
    opened(swarm)
    item = inbox.send("operator", FRONT, "a question")
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    close(swarm)
    assert inbox.redirect(item.id, ONE, SECOND, f"handed off to {SECOND}") is not None
    assert stand_in.return_mail(swarm, SLUG) == []
    assert held(swarm) == {SECOND: [item.id]}


@pytest.mark.feature("stand-in-return-mail")
def test_a_notice_for_one_life_does_not_reach_the_front_door_that_came_back(
    swarm: RedisStore,  # noqa: F811
) -> None:
    opened(swarm)
    notice = InboxStore(swarm.redis).send("swarm", ONE, quota_notice.HURRY)
    placed = held(swarm)
    assert notice.address == SECOND_SLAVE
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) == []
    assert held(swarm) == placed


@pytest.mark.feature("stand-in-return-mail")
def test_items_held_by_the_hive_of_slave_two_go_back(swarm: RedisStore) -> None:  # noqa: F811
    from scripts.hive import auth

    swarm.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    swarm.redis.sadd(auth.INDEX, "m1")
    without_slave_two(swarm)
    name = swarm.next_name(SLUG, "slave")
    swarm.start_execution(SLUG, AgentRecord(name, "slave", "slave", seat=SECOND_SLAVE, hive="m1", state="working"))
    swarm.seats.occupy(SECOND_SLAVE, name, at=2)
    opened(swarm)
    inbox = InboxStore(swarm.redis, world="")
    away = inbox.home_store(SECOND_SLAVE)
    item = inbox.send("operator", SLAVE, "a question")
    assert (away.world, [row.id for row in away.open_items(SECOND_SLAVE)]) == ("m1", [item.id])
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    assert away.open_items(SECOND_SLAVE) == []
    assert held(swarm) == {SLAVE: [item.id]}


@pytest.mark.feature("stand-in-return-mail")
@pytest.mark.parametrize("front_hive", ["", "m1"])
@pytest.mark.parametrize("relayed", [True, False])
def test_an_item_a_worker_of_another_hive_wrote_goes_back_too(
    swarm: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    relayed: bool,
    front_hive: str,
) -> None:
    from scripts.hive import auth
    from scripts.inbox import relay
    from tests.hive.test_member_scope import as_member

    swarm.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    swarm.redis.sadd(auth.INDEX, "m1")
    name, front = swarm.next_name(SLUG, "eng"), swarm.next_name(SLUG, "master")
    swarm.start_execution(SLUG, AgentRecord(name, "eng", "t1", seat=f"eng-9@{SLUG}", hive="m1", state="working"))
    swarm.start_execution(SLUG, AgentRecord(front, "master", "master", seat=FRONT, hive=front_hive, state="working"))
    swarm.seats.occupy(FRONT, front, at=2)
    opened(swarm)
    with monkeypatch.context() as member:
        as_member(member)
        item = InboxStore(swarm.redis).send(name, FRONT, "done")
    if relayed:
        assert relay.relay(swarm.redis) == [item.id]
        assert held(swarm) == {SECOND_SLAVE: [item.id]}
    returning(swarm)
    close(swarm)
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    assert relay.relay(swarm.redis) == []
    home = InboxStore(swarm.redis, world=front_hive)
    assert [(row.id, row.state) for row in home.open_items(FRONT)] == [(item.id, "pending")]
    assert stand_in.return_mail(swarm, SLUG) == []


@pytest.mark.feature("stand-in-return-mail")
def test_an_item_handed_on_before_the_relay_still_reaches_that_seat(
    swarm: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import auth
    from scripts.inbox import relay
    from tests.hive.test_member_scope import as_member

    swarm.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    swarm.redis.sadd(auth.INDEX, "m1")
    third, second = swarm.next_name(SLUG, "master"), swarm.next_name(SLUG, "master")
    for name, seat in ((third, THIRD), (second, SECOND)):
        swarm.start_execution(SLUG, AgentRecord(name, "master", "master", seat=seat, hive="m1", state="working"))
        swarm.seats.occupy(seat, name, at=2)
    opened(swarm)
    with monkeypatch.context() as member:
        as_member(member)
        inbox = InboxStore(swarm.redis)
        item = inbox.send(third, FRONT, "a question")
        assert item.address == SECOND
        assert inbox.redirect(item.id, second, SECOND_SLAVE, f"handed off to {SECOND_SLAVE}") is not None
    assert relay.relay(swarm.redis) == [item.id]
    assert held(swarm) == {SECOND_SLAVE: [item.id]}
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    assert held(swarm) == {FRONT: [item.id]}


@pytest.mark.feature("stand-in-return-mail")
@pytest.mark.parametrize("due", ["acting", "returning", "returned"])
@pytest.mark.parametrize(("name", "expression", "owner", "seat", "receiver"), [*STANDING, *BY_HAND])
def test_a_cron_due_during_the_change_fires_once_and_next_at_the_home_pair(
    swarm: RedisStore,  # noqa: F811
    name: str,
    expression: str,
    owner: str,
    seat: str,
    receiver: str,
    due: str,
) -> None:
    on = seat_crons.document(swarm, SLUG)
    slot = commands.add_cron(on, owner, InboxSlot(seat), "a duty", expression=expression, now=T0)["due"]
    steps: list[tuple[str, Callable[[RedisStore], object]]] = [
        ("acting", opened),
        ("returning", returning),
        ("returned", lambda held_by: stand_in.return_mail(held_by, SLUG)),
        ("closed", close),
    ]
    reached = False
    for step, change in steps:
        change(swarm)
        reached = reached or step == due
        if reached:
            seat_crons.fire(swarm, SLUG, slot + 1)
    stand_in.return_mail(swarm, SLUG)
    seat_crons.fire(swarm, SLUG, slot + 2)
    home = FRONT if receiver == SECOND else SLAVE
    fired = held(swarm)
    assert {at: len(ids) for at, ids in fired.items()} == {seat: 1}, name

    seat_crons.fire(swarm, SLUG, commands.entries(on, "cron")[0]["due"] + 1)
    before = {item_id for ids in fired.values() for item_id in ids}
    new = {at: [item_id for item_id in ids if item_id not in before] for at, ids in held(swarm).items()}
    assert {at: len(ids) for at, ids in new.items() if ids} == {home: 1}, name


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    at = SimpleNamespace(now=T0)
    monkeypatch.setattr(stand_in, "time", SimpleNamespace(time=lambda: at.now))
    monkeypatch.setattr(progress_email, "server_now", lambda _store: at.now)
    return at


Mail = Callable[[str, str], str]


@pytest.fixture
def mail(
    swarm: RedisStore,  # noqa: F811
    clock: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Mail:
    """The progress email command as a swarm agent runs it, on a mail that is due every 4 hours and due now."""
    monkeypatch.setattr(store, "connect", lambda: swarm)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    given = {"enabled": True, "cadence_hours": 4}
    progress_email.change(swarm, "repo", tmp_path, lambda kept: progress_email.settings(kept, given, T0 - 1))

    def run(name: str, action: str) -> str:
        monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
        capsys.readouterr()
        progress_email.main([action, "repo"])
        return capsys.readouterr().out.strip()

    return run


def record_sent(swarm: RedisStore, clock: SimpleNamespace, home: Path) -> None:  # noqa: F811
    report: dict[str, Any] = {"left": 3, "commits": [], "digest": "d1", "message_id": "m1"}

    def leave(kept: progress_email.Record) -> None:
        kept["history"]["pending"] = {**report, "review": None}
        progress_email.sent(kept, report, clock.now)

    progress_email.change(swarm, "repo", home, leave)


@pytest.mark.feature("stand-in-return-mail")
def test_the_return_waits_for_a_mail_in_flight_and_it_goes_out_once(
    swarm: RedisStore,  # noqa: F811
    clock: SimpleNamespace,
    mail: Mail,
    tmp_path: Path,
) -> None:
    opened(swarm)
    item = InboxStore(swarm.redis).send("operator", FRONT, "a question")
    assert mail(SLAVE_TWO, "lock") == "locked"
    clock.now += 60
    returning(swarm)
    assert stand_in.return_mail(swarm, SLUG) is None
    assert held(swarm) == {SECOND: [item.id]}
    assert mail(SLAVE_TWO, "renew") == "locked"
    record_sent(swarm, clock, tmp_path)
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    close(swarm)
    assert (mail(HOME_SLAVE, "due"), mail(HOME_SLAVE, "lock")) == ("no", "refused")
    assert (mail(SLAVE_TWO, "due"), mail(SLAVE_TWO, "lock")) == ("no", "refused")


@pytest.mark.feature("stand-in-return-mail")
def test_the_lock_of_a_sender_that_died_holds_the_return_no_longer_than_its_time(
    swarm: RedisStore,  # noqa: F811
    clock: SimpleNamespace,
    mail: Mail,
) -> None:
    opened(swarm)
    item = InboxStore(swarm.redis).send("operator", FRONT, "a question")
    assert mail(SLAVE_TWO, "lock") == "locked"
    clock.now += 60
    returning(swarm)
    clock.now = T0 + LOCK_S - 1
    assert stand_in.return_mail(swarm, SLUG) is None
    clock.now = T0 + LOCK_S
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    close(swarm)
    assert mail(SLAVE_TWO, "renew") == "refused"
    assert (mail(HOME_SLAVE, "due"), mail(HOME_SLAVE, "lock")) == ("yes", "locked")
    assert mail(SLAVE_TWO, "renew") == "refused"


@pytest.mark.feature("stand-in-return-mail")
def test_a_renewed_lock_does_not_hold_the_return_past_the_lock_time_and_no_second_mail_starts(
    swarm: RedisStore,  # noqa: F811
    clock: SimpleNamespace,
    mail: Mail,
    tmp_path: Path,
) -> None:
    opened(swarm)
    item = InboxStore(swarm.redis).send("operator", FRONT, "a question")
    assert mail(SLAVE_TWO, "lock") == "locked"
    clock.now = back = T0 + 60
    returning(swarm)
    clock.now = back + 600
    assert mail(SLAVE_TWO, "renew") == "locked"
    clock.now = back + LOCK_S - 1
    assert stand_in.return_mail(swarm, SLUG) is None
    clock.now = back + LOCK_S
    assert stand_in.return_mail(swarm, SLUG) == [item.id]
    close(swarm)
    assert (mail(SLAVE_TWO, "renew"), mail(HOME_SLAVE, "lock")) == ("refused", "refused")
    record_sent(swarm, clock, tmp_path)
    assert mail(HOME_SLAVE, "due") == "no"


@pytest.mark.feature("stand-in-return-mail")
def test_the_live_check_fails_once_the_return_leaves_mail_behind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.feature_checks import stand_in_mail

    def nothing(store: RedisStore, slug: str) -> list[str]:
        return []

    assert stand_in_mail.main() == 0
    monkeypatch.setattr(stand_in, "return_mail", nothing)
    assert stand_in_mail.main() == 1
    assert "FAIL" in capsys.readouterr().out
