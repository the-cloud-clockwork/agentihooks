"""The progress email's settings, last send time and send lock are one record in the swarm store, alike on every
computer."""

import io
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import cli_delegates
from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.seat_brief import sources
from scripts.swarm import progress_email, seat_crons, store
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import stand_in

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT, SLAVE = "master@sw", "slave@sw"
ADDRESS = "someone@example.com"
EMAIL_CHECK = "13,43 * * * *"
Command = Callable[..., tuple[int, str]]
reading_time = SimpleNamespace(time=time)


def stamp(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def at(clock: str) -> float:
    return datetime.fromisoformat(f"2026-12-{clock}:00").replace(tzinfo=UTC).timestamp()


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def move(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], Path]:
    """Puts the test on another computer, each with its own home."""

    def to(computer: str) -> Path:
        home = tmp_path / computer
        home.mkdir(exist_ok=True)
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", f"slave-on-{computer}")
        return home

    return to


@pytest.fixture
def email(redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Command:
    monkeypatch.setattr(store, "connect", lambda: RedisStore(redis))
    monkeypatch.setattr(progress_email, "server_now", lambda _store: reading_time.time())

    def run(*argv: str, given: Any = None) -> tuple[int, str]:
        command = cli_delegates.delegated_cli(["progress-email"])
        assert command is not None
        if argv[0] == "sent":
            now = reading_time.time()
            given = {**(given or {}), "digest": "d1"}

            def approved(record: progress_email.Record) -> None:
                record["history"]["pending"] = {
                    **given,
                    "at": now,
                    "review": {"digest": "d1", "author": "writer", "reviewer": "reader", "at": now},
                }

            progress_email.change(RedisStore(redis), "repo", Path.home(), approved)
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(given)))
        capsys.readouterr()
        code = command([*argv, "repo"])
        return code, capsys.readouterr().out.strip()

    return run


def folder(home: Path, sent: str, **state: Any) -> Path:
    found = home / ".swarm-progress-notification-email" / "repo"
    found.mkdir(parents=True, exist_ok=True)
    kept = {"enabled": True, "cadence_hours": 4, "recipient": ADDRESS, "branch": "dev", **state}
    (found / "state.json").write_text(json.dumps(kept))
    (found / "history.json").write_text(json.dumps({"last_sent": sent, "reported_commits": ["a1"], "left": 7}))
    return found


@pytest.mark.feature("progress-email-state-in-store")
@pytest.mark.parametrize(("hours", "answer"), [(5, "yes"), (3, "no")])
def test_a_second_computer_with_no_folder_gives_the_same_due_answer(
    move: Callable[[str], Path], email: Command, hours: float, answer: str
) -> None:
    folder(move("workstation"), stamp(hours))
    assert email("due") == (0, answer)
    assert not list(move("hive").iterdir())
    assert email("due") == (0, answer)


@pytest.mark.feature("progress-email-state-in-store")
def test_a_second_computer_with_no_folder_raises_the_same_alarm_once(
    redis: Any, move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm = RedisStore(redis)
    swarm.create(SwarmConfig(SLUG, "/dev/repo", 2, 1))
    for lane, name, seat in (("master", "sw-master-1", FRONT), ("slave", "sw-slave-1", SLAVE)):
        swarm.put_agent(SLUG, AgentRecord(name, lane, lane, pane_id="p", seat=seat, state="working"))
        swarm.seats.occupy(seat, name, 1)
    folder(move("workstation"), "2026-12-24T19:44:40Z")
    email("due")

    def alarms(computer: str, clock: str) -> list[str]:
        move(computer)
        monkeypatch.setattr(seat_crons, "EMAIL_READ", {})
        host = Scheduler(RedisStateStore(redis, "scheduler"), machine=computer)
        host.change(lambda kept: kept.update({seat_crons.SERVED: {SLUG: True}}))
        seat_crons.serve(host, now=at(clock))
        return [item.text for item in InboxStore(redis).inbox(FRONT)]

    assert alarms("hive", "25T00:12") == []
    [text] = alarms("hive", "25T00:13")
    assert "2026-12-24 23:43 UTC" in text and "agentihooks progress-email read repo" in text
    assert alarms("workstation", "25T00:14") == [text]


@pytest.mark.feature("progress-email-state-in-store")
def test_the_email_cron_follows_the_record_on_a_computer_with_no_folder(
    redis: Any, move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    folder(move("workstation"), stamp(1))
    email("due")
    home = move("hive")
    on = Scheduler(RedisStateStore(redis, "scheduler"), machine="hive")

    def kept() -> list[str]:
        seat_crons.ensure(on, SwarmConfig(SLUG, "/dev/repo", 2, 1), home)
        views: list[dict[str, Any]] = commands.entries(on, "cron")
        return [view["expression"] for view in views if view["expression"] == EMAIL_CHECK]

    assert kept() == [EMAIL_CHECK]
    email("settings", given={"enabled": False, "cadence_hours": None})
    assert kept() == []


@pytest.mark.feature("progress-email-state-in-store")
def test_a_lock_taken_on_one_computer_is_refused_on_the_other(move: Callable[[str], Path], email: Command) -> None:
    folder(move("workstation"), stamp(5))
    assert email("lock") == (0, "locked")
    move("hive")
    assert email("lock") == (1, "refused")
    email("unlock")
    assert email("lock") == (1, "refused")
    move("workstation")
    email("unlock")
    move("hive")
    assert email("lock") == (0, "locked")


@pytest.mark.feature("progress-email-state-in-store")
def test_a_lock_left_for_fifteen_minutes_is_taken_over(
    move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = at("25T08:00")
    monkeypatch.setattr(reading_time, "time", lambda: now)
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    assert email("lock") == (0, "locked")
    move("hive")
    now += 15 * 60 - 1
    assert email("lock") == (1, "refused")
    now += 1
    assert email("lock") == (0, "locked")
    move("workstation")
    assert email("renew") == (1, "refused")
    move("hive")
    email("sent", given={"left": 3, "commits": []})
    move("workstation")
    assert email("renew") == (1, "refused")


@pytest.mark.feature("progress-email-state-in-store")
def test_a_renewed_lock_holds_another_fifteen_minutes(
    move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = at("25T08:00")
    monkeypatch.setattr(reading_time, "time", lambda: now)
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    assert email("lock") == (0, "locked")
    now += 14 * 60
    assert email("renew") == (0, "locked")
    move("hive")
    now += 14 * 60
    assert email("lock") == (1, "refused")


@pytest.mark.feature("progress-email-state-in-store")
def test_an_email_sent_from_one_computer_is_not_due_on_the_other(move: Callable[[str], Path], email: Command) -> None:
    folder(move("workstation"), stamp(5))
    assert email("lock") == (0, "locked")
    assert email("sent", given={"left": 3, "commits": ["b2", "a1"]})[0] == 0
    move("hive")
    assert email("due") == (0, "no")
    assert email("lock") == (1, "refused")
    history = json.loads(email("read")[1])["history"]
    assert history["reported_commits"] == ["a1", "b2"] and history["left"] == 3
    assert datetime.now(UTC) - datetime.fromisoformat(history["last_sent"]) < timedelta(minutes=5)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    held = SimpleNamespace(now=0.0)
    monkeypatch.setattr(reading_time, "time", lambda: held.now)
    return held


def sending_checks(email: Command, clock: SimpleNamespace, first: str, last: str) -> list[str]:
    """Run the due check at every 13 and 43 between the two times and send on each yes, every answer a little sooner
    after its check than the one before; the checks that sent."""
    sent: list[str] = []
    checks = range(int(at(first)), int(at(last)) + 1, 1800)
    for left, check in zip(reversed(range(len(checks))), checks):
        clock.now = check + left
        if email("due") == (0, "yes"):
            assert email("lock") == (0, "locked")
            clock.now += 100
            assert email("renew") == (0, "locked")
            assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
            sent.append(datetime.fromtimestamp(check, UTC).strftime("%dT%H:%M"))
    return sent


@pytest.mark.feature("progress-email-keeps-hour")
def test_four_emails_with_a_check_twice_an_hour_stay_four_hours_apart(
    move: Callable[[str], Path], email: Command, clock: SimpleNamespace
) -> None:
    folder(move("workstation"), "2026-12-24T18:44:40Z")
    sent = sending_checks(email, clock, "24T19:13", "25T11:13")
    assert sent == ["24T22:43", "25T02:43", "25T06:43", "25T10:43"]


@pytest.mark.feature("progress-email-keeps-hour")
def test_a_late_email_is_followed_four_hours_after_the_check_that_sent_it(
    move: Callable[[str], Path], email: Command, clock: SimpleNamespace
) -> None:
    folder(move("workstation"), "2026-12-24T18:44:40Z")
    assert sending_checks(email, clock, "25T01:13", "25T09:43") == ["25T01:13", "25T05:13", "25T09:13"]


@pytest.mark.feature("progress-email-keeps-hour")
@pytest.mark.parametrize("sent", ["24T22:43:00", "24T22:44:40", "24T23:12:59"])
def test_the_due_time_counts_from_the_last_check_at_or_before_the_send(
    move: Callable[[str], Path], email: Command, clock: SimpleNamespace, sent: str
) -> None:
    folder(move("workstation"), f"2026-12-{sent}Z")
    clock.now = at("25T02:43") - 1
    assert (email("due"), email("lock")) == ((0, "no"), (1, "refused"))
    clock.now += 1
    assert (email("due"), email("lock")) == ((0, "yes"), (0, "locked"))


@pytest.fixture
def sit(redis: Any, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Puts the test in the session of the swarm agent in that seat; an empty seat is an engineer that holds none."""
    swarm = RedisStore(redis)
    swarm.create(SwarmConfig(SLUG, "/dev/repo", 2, 1))
    names: dict[str, str] = {}

    def to(seat: str) -> None:
        if seat not in names:
            lane = seat.partition("-")[0] or "eng"
            names[seat] = swarm.next_name(SLUG, lane)
            address = f"{seat}@{SLUG}" if seat else ""
            record = AgentRecord(names[seat], lane, seat or "t1", pane_id="p", seat=address, state="working")
            swarm.put_agent(SLUG, record)
        monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", names[seat])

    return to


def take_over(redis: Any) -> None:
    second = stand_in.Candidate("master-2@sw", "spare")
    assert stand_in.open_record(redis, SLUG, 0, second, "root", "root is silent", 1)


@pytest.mark.feature("stand-in-status-mail")
@pytest.mark.parametrize(
    ("taken_over", "seat", "answered"),
    [
        (False, "slave", True),
        (False, "master", True),
        (False, "slave-2", False),
        (False, "master-2", False),
        (False, "", False),
        (True, "slave-2", True),
        (True, "master-2", True),
        (True, "slave", False),
        (True, "master", False),
        (True, "slave-3", False),
        (True, "", False),
    ],
)
def test_only_the_acting_pair_is_told_to_send(
    redis: Any,
    move: Callable[[str], Path],
    sit: Callable[[str], None],
    email: Command,
    taken_over: bool,
    seat: str,
    answered: bool,
) -> None:
    folder(move("workstation"), stamp(5))
    if taken_over:
        take_over(redis)
    sit(seat)
    told = ((0, "yes"), (0, "locked"), (0, "locked")) if answered else ((0, "no"), (1, "refused"), (1, "refused"))
    assert (email("due"), email("lock"), email("renew")) == told


@pytest.mark.feature("stand-in-status-mail")
def test_a_session_outside_a_swarm_is_answered_while_another_master_acts(
    redis: Any, move: Callable[[str], Path], email: Command
) -> None:
    folder(move("workstation"), stamp(5))
    take_over(redis)
    assert (email("due"), email("lock"), email("renew")) == ((0, "yes"), (0, "locked"), (0, "locked"))


@pytest.mark.feature("stand-in-status-mail")
def test_a_sender_that_lost_the_duties_during_its_work_does_not_send_and_the_mail_goes_out_once(
    redis: Any, move: Callable[[str], Path], sit: Callable[[str], None], email: Command, clock: SimpleNamespace
) -> None:
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    clock.now = at("25T08:00")
    sit("slave")
    assert email("lock") == (0, "locked")
    take_over(redis)
    assert (email("renew"), email("due"), email("lock")) == ((1, "refused"), (0, "no"), (1, "refused"))
    sit("slave-2")
    assert (email("due"), email("lock")) == ((0, "yes"), (1, "refused"))
    clock.now += 15 * 60
    assert (email("lock"), email("renew")) == ((0, "locked"), (0, "locked"))
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    assert email("due") == (0, "no")
    assert stand_in.close_record(redis, SLUG, 1, 2)
    sit("slave")
    assert (email("due"), email("lock")) == ((0, "no"), (1, "refused"))
    clock.now += 4 * 3600
    assert (email("due"), email("lock")) == ((0, "yes"), (0, "locked"))


@pytest.mark.feature("stand-in-status-mail")
def test_a_mail_that_left_as_the_duties_moved_is_recorded_and_not_sent_again(
    redis: Any, move: Callable[[str], Path], sit: Callable[[str], None], email: Command
) -> None:
    folder(move("workstation"), stamp(5))
    sit("slave")
    assert (email("lock"), email("renew")) == ((0, "locked"), (0, "locked"))
    take_over(redis)
    sit("slave-2")
    assert email("lock") == (1, "refused")
    sit("slave")
    assert email("sent", given={"left": 3, "commits": ["b2"]}) == (0, "recorded")
    sit("slave-2")
    assert (email("due"), email("lock")) == ((0, "no"), (1, "refused"))
    assert json.loads(email("read")[1])["history"]["reported_commits"] == ["a1", "b2"]


@pytest.mark.feature("status-mail-keeps-sender")
@pytest.mark.parametrize("seat", ["slave", "master-2", ""])
def test_a_sent_email_keeps_the_seat_and_agent_that_sent_it(
    move: Callable[[str], Path], sit: Callable[[str], None], email: Command, clock: SimpleNamespace, seat: str
) -> None:
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    clock.now = at("25T08:00")
    sit(seat)
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    history = json.loads(email("read")[1])["history"]
    address, agent = f"{seat}@{SLUG}" if seat else "", os.environ["AGENTIHOOKS_AGENT_NAME"]
    assert history["sender"] == {"seat": address, "agent": agent, "at": history["last_sent"]}


@pytest.mark.feature("status-mail-keeps-sender")
def test_a_session_outside_a_swarm_is_kept_by_its_name_alone(
    redis: Any, move: Callable[[str], Path], email: Command
) -> None:
    folder(move("workstation"), stamp(5))
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    record = progress_email.read(RedisStore(redis), "repo", Path.home())
    assert record is not None
    sender = progress_email.sent_by(record)
    assert sender is not None and (sender["seat"], sender["agent"]) == ("", "slave-on-workstation")


@pytest.mark.feature("status-mail-keeps-sender")
def test_a_sender_known_by_an_older_name_is_kept_by_its_current_one(
    redis: Any,
    move: Callable[[str], Path],
    sit: Callable[[str], None],
    email: Command,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder(move("workstation"), stamp(5))
    sit("master")
    current = os.environ["AGENTIHOOKS_AGENT_NAME"]
    cast(Any, RedisStore(redis)).names.alias("sw-master-1", current)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "sw-master-1")
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    sender = json.loads(email("read")[1])["history"]["sender"]
    assert (sender["seat"], sender["agent"]) == (FRONT, current)


@pytest.mark.feature("status-mail-keeps-sender")
def test_a_mail_that_left_is_recorded_without_a_name_while_the_agents_cannot_be_read(
    move: Callable[[str], Path], sit: Callable[[str], None], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder(move("workstation"), stamp(5))
    sit("slave")
    with monkeypatch.context() as broken:
        broken.setattr(sources.RedisSeat, "agent", Mock(side_effect=ConnectionError("no answer")))
        assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    assert json.loads(email("read")[1])["history"]["sender"] is None
    assert email("due") == (0, "no")


@pytest.mark.feature("status-mail-keeps-sender")
def test_a_record_without_the_name_or_with_that_of_an_earlier_send_names_nobody(
    redis: Any, move: Callable[[str], Path], email: Command, clock: SimpleNamespace
) -> None:
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    old = progress_email.read(RedisStore(redis), "repo", Path.home())
    assert old is not None and progress_email.sent_by(old) is None
    assert progress_email.sent_at(old) == at("25T00:00")
    clock.now = at("25T08:00")
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    kept = progress_email.read(RedisStore(redis), "repo", Path.home())
    assert kept is not None and progress_email.sent_by(kept) is not None
    kept["history"]["last_sent"] = "2026-12-25T12:00:00Z"
    assert progress_email.sent_by(kept) is None


@pytest.mark.feature("status-mail-keeps-sender")
def test_the_name_of_the_sender_does_not_move_the_next_email(
    redis: Any, move: Callable[[str], Path], email: Command, clock: SimpleNamespace
) -> None:
    folder(move("workstation"), "2026-12-25T00:00:00Z")
    clock.now = at("25T08:14")
    assert email("sent", given={"left": 3, "commits": []}) == (0, "recorded")
    record = progress_email.read(RedisStore(redis), "repo", Path.home())
    assert record is not None and record["history"].pop("sender")
    assert progress_email.due_at(record) == at("25T12:13")
    clock.now = at("25T12:13") - 1
    assert email("due") == (0, "no")
    clock.now += 1
    assert email("due") == (0, "yes")


@pytest.mark.feature("progress-email-state-in-store")
def test_the_folder_comes_over_once(move: Callable[[str], Path], email: Command) -> None:
    home = move("workstation")
    folder(home, stamp(1))
    assert email("due") == (0, "no")
    folder(home, stamp(9), cadence_hours=1)
    assert email("due") == (0, "no")
    assert json.loads(email("read")[1])["state"]["cadence_hours"] == 4


@pytest.mark.feature("progress-email-state-in-store")
def test_a_computer_that_asks_first_leaves_the_folder_to_come_over(move: Callable[[str], Path], email: Command) -> None:
    move("hive")
    assert email("due") == (0, "no")
    assert email("lock") == (1, "refused")
    assert json.loads(email("read")[1]) == {"state": {}, "history": {}}
    folder(move("workstation"), stamp(5))
    assert email("due") == (0, "yes")
    move("hive")
    assert email("due") == (0, "yes")


@pytest.mark.feature("progress-email-state-in-store")
def test_a_first_setup_needs_no_folder_and_its_first_email_is_due_at_once(
    move: Callable[[str], Path], email: Command
) -> None:
    home = move("hive")
    assert email("settings", given={"enabled": False, "recipient": ADDRESS})[0] == 0
    assert email("due") == (0, "no")
    assert email("settings", given={"enabled": True, "cadence_hours": 4})[0] == 0
    assert email("due") == (0, "yes")
    assert not list(home.iterdir())


@pytest.mark.feature("progress-email-state-in-store")
def test_the_address_is_shown_only_when_asked_for(move: Callable[[str], Path], email: Command) -> None:
    folder(move("workstation"), stamp(5))
    given = {"settings": {"branch": "dev"}, "sent": {"left": 1, "commits": []}}
    for action in ("read", "due", "lock", "sent", "unlock", "settings"):
        assert ADDRESS not in email(action, given=given.get(action))[1]
    assert json.loads(email("read", "--address")[1])["state"]["recipient"] == ADDRESS


@pytest.mark.feature("progress-email-doc-copy")
def test_a_copy_saved_on_one_computer_is_the_one_another_reads(
    move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = at("25T08:28")
    monkeypatch.setattr(reading_time, "time", lambda: now)
    move("workstation")
    assert email("doc") == (0, "null")
    assert email("save-doc", given={"title": "first words"}) == (0, "saved")
    now += 60
    assert email("save-doc", given={"title": "second words"}) == (0, "saved")
    move("hive")
    code, printed = email("doc")
    assert code == 0
    assert json.loads(printed) == {
        "saved_at": now,
        "by": "slave-on-workstation",
        "document": {"title": "second words"},
    }
    assert json.loads(email("read")[1]) == {"state": {}, "history": {}}


@pytest.mark.feature("progress-email-doc-copy")
@pytest.mark.parametrize("given", [None, {}, [], "words"])
def test_what_is_no_document_never_replaces_the_copy(move: Callable[[str], Path], email: Command, given: Any) -> None:
    move("workstation")
    email("save-doc", given={"title": "kept"})
    assert email("save-doc", given=given) == (1, "refused")
    assert json.loads(email("doc")[1])["document"] == {"title": "kept"}


@pytest.mark.feature("progress-email-review-gate")
def test_a_review_saved_on_one_computer_is_the_one_another_reads(
    move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch, redis: Any
) -> None:
    now = at("25T08:28")
    monkeypatch.setattr(reading_time, "time", lambda: now)
    move("workstation")

    def held(record: progress_email.Record) -> None:
        record["lock"] = {"by": "writer", "at": now}

    progress_email.change(RedisStore(redis), "repo", Path.home(), held)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "reader")
    assert email("review") == (0, "null")
    facts = [{"fact": "3 tasks left", "verdict": "right", "looked_at": "the priorities doc"}]
    given = {"digest": "d1", "facts": facts, "verdict": "ok", "author": "forged", "doc_at": now, "left_at": now}
    assert email("review-save", given=given) == (0, "saved")
    move("hive")
    assert json.loads(email("review")[1]) == {
        **given,
        "author": "writer",
        "reviewer": "reader",
        "at": now,
        "report_digest": "",
    }


@pytest.mark.feature("progress-email-review-gate")
@pytest.mark.parametrize(
    "given", [None, {}, [], "words", {"digest": "d2"}, {"digest": "d2", "facts": "not-a-list", "verdict": "ok"}]
)
def test_what_is_no_review_never_replaces_the_stored_one(
    move: Callable[[str], Path], email: Command, given: Any
) -> None:
    move("workstation")
    email("review-save", given={"digest": "d1", "facts": [], "verdict": "bad"})
    assert email("review-save", given=given) == (1, "refused")
    assert json.loads(email("review")[1])["digest"] == "d1"


@pytest.mark.feature("progress-email-review-gate")
@pytest.mark.parametrize(
    "defect", ["missing", "digest", "stale", "future", "wrong", "not provable", "evidence", "independence"]
)
def test_sent_refuses_an_unreviewed_or_unproven_mail(defect: str) -> None:
    record = progress_email.Record(state={}, history={}, lock=None, set_at=0, review=None)
    given: dict[str, Any] = {
        "digest": "d1",
        "author": "writer",
        "reviewer": "reader",
        "doc_at": 1000.0,
        "left_at": 1000.0,
        "verdict": "ok",
        "facts": [{"fact": "3 tasks left", "verdict": "right", "looked_at": "live doc"}],
    }
    reviewed_at = 1000.0
    if defect == "digest":
        given["digest"] = "other"
    elif defect == "stale":
        reviewed_at = 99.0
    elif defect == "future":
        reviewed_at = 1001.0
    elif defect in ("wrong", "not provable"):
        given["facts"][0]["verdict"] = defect
    elif defect == "evidence":
        given["facts"][0]["looked_at"] = ""
    elif defect == "independence":
        given["reviewer"] = "writer"
    if defect != "missing":
        progress_email.review_save(record, given, reviewed_at)
    with pytest.raises(ValueError):
        progress_email.sent(record, {"left": 3, "commits": [], "digest": "d1"}, 1000.0)
    assert record["history"] == {}


@pytest.mark.feature("progress-email-review-gate")
def test_a_successful_slow_send_is_recorded_once_after_approval() -> None:
    record = progress_email.Record(
        state={"enabled": True, "cadence_hours": 4},
        history={},
        lock={"by": "writer", "at": 1000.0},
        set_at=0,
        review=None,
    )
    progress_email.review_save(
        record,
        {
            "digest": "d1",
            "author": "writer",
            "reviewer": "reader",
            "verdict": "ok",
            "facts": [{"fact": "three left", "verdict": "right", "looked_at": "live doc"}],
            "doc_at": 1000.0,
            "left_at": 1000.0,
        },
        1000.0,
    )
    record["history"]["pending"] = {
        "digest": "d1",
        "at": 1000.0,
        "left": 3,
        "commits": ["a1"],
        "review": record["review"],
    }
    report = {"left": 3, "commits": ["a1"], "digest": "d1", "message_id": "m1"}
    progress_email.sent(record, report, 2801.0)
    kept = dict(record["history"])
    progress_email.sent(record, report, 3000.0)
    assert record["history"] == kept
    assert record["review"] is None
    assert "pending" not in record["history"]
    assert record["history"]["reported_commits"] == ["a1"]
    assert not progress_email.due(record, 3000.0)


@pytest.mark.feature("progress-email-review-gate")
def test_a_legacy_review_is_refused_without_a_key_error() -> None:
    legacy = {
        "digest": "d1",
        "verdict": "ok",
        "at": 1000.0,
        "facts": [{"fact": "x", "verdict": "right", "looked_at": "live"}],
    }
    assert progress_email.review_errors(legacy, "d1", 1000.0)


@pytest.mark.feature("progress-email-review-gate")
def test_an_inflight_mail_cannot_be_taken_over_or_sent_again() -> None:
    record = progress_email.Record(
        state={"enabled": True, "cadence_hours": 4},
        history={"pending": {"digest": "d1", "at": 1000.0}},
        lock={"by": "writer", "at": 1000.0},
        set_at=0,
        review=None,
    )
    assert not progress_email.due(record, 5000.0)
    assert not progress_email.lock(record, "other", 5000.0)


@pytest.mark.feature("progress-email-review-gate")
def test_send_reads_reviewed_files_and_records_a_slow_provider_once(
    move: Callable[[str], Path], email: Command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm import operator_email

    now = float(int(reading_time.time()))
    monkeypatch.setattr(reading_time, "time", lambda: now)
    folder(move("workstation"), stamp(5))
    assert email("lock")[0] == 0
    heading = datetime.fromtimestamp(now, UTC).strftime("What is left updated %Y-%m-%dT%H:%M:%SZ")
    document = {
        "body": {
            "content": [
                {
                    "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": heading}}],
                    }
                }
            ]
        }
    }
    assert email("save-doc", given=document)[0] == 0
    doc_at = json.loads(email("doc")[1])["saved_at"]
    mail = {"subject": "status", "html": "<p>three left</p>", "text": "three left"}
    message = tmp_path / "mail.json"
    message.write_text(json.dumps(mail))
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "repo": "repo",
                "doc": {"left": 3},
                "details": [{"sha": "a1"}],
                "doc_at": doc_at,
                "left_at": now,
            }
        )
    )
    with monkeypatch.context() as reader:
        reader.setenv("AGENTIHOOKS_AGENT_NAME", "reader")
        reader.setenv("CODEX_THREAD_ID", "reader-thread")
        reader.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        reader.delenv("CLAUDE_SESSION_ID", raising=False)
        assert (
            email(
                "review-save",
                "--mail",
                str(message),
                "--report",
                str(report),
                given={
                    "facts": [{"fact": "three left", "verdict": "right", "looked_at": "live"}],
                },
            )[0]
            == 0
        )
    calls: list[dict[str, Any]] = []

    def gateway(url: str, bearer: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append(arguments)
        monkeypatch.setattr(reading_time, "time", lambda: now + 1900)
        return {"status": "sent", "message_id": "m1"}

    monkeypatch.setenv(operator_email.GATEWAY_KEY, "fixture")
    monkeypatch.setenv(operator_email.GATEWAY_URL, "https://example.invalid")
    monkeypatch.setattr(operator_email, "gateway_send", gateway)
    message.write_text(json.dumps({**mail, "subject": "changed after review"}))
    assert email("send", "--mail", str(message), "--report", str(report))[0] != 0
    assert not calls
    message.write_text(json.dumps(mail))
    assert email("send", "--mail", str(message), "--report", str(report))[0] == 0
    assert len(calls) == 1
    assert calls[0]["subject"] == mail["subject"] and calls[0]["body"] == mail["html"]
    assert email("send", "--mail", str(message), "--report", str(report))[0] != 0
    assert len(calls) == 1
    assert json.loads(email("read")[1])["history"]["reported_commits"] == ["a1"]


@pytest.mark.feature("progress-email-review-gate")
def test_review_time_comes_from_the_store_clock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    record = progress_email.Record(
        state={},
        history={},
        lock={"by": "writer", "at": 1000.0},
        set_at=0,
        review=None,
    )
    client = Mock(time=Mock(return_value=(1000, 0)), hget=Mock(return_value=None))
    monkeypatch.setattr(store, "connect", lambda: RedisStore(client))
    monkeypatch.setattr(progress_email, "change", lambda store, repo, home, edit: edit(record))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "reader")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "digest": "exact",
                    "facts": [{"fact": "one left", "verdict": "right", "looked_at": "live"}],
                    "verdict": "ok",
                    "author": "forged",
                    "doc_at": 1000.0,
                    "left_at": 1000.0,
                }
            )
        ),
    )
    assert progress_email.main(["review-save", "repo"]) == 0
    assert record["review"] is not None
    assert record["review"]["at"] == 1000.0 and record["review"]["author"] == "writer"
