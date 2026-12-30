"""The restart check files what a restart of the home machine left broken, once, and is silent about every other gap."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import reports
from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import progress_email, restart_check, seat_crons
from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_v2 import stand_in
from tests.swarm.test_stand_in_round import FRONT, HOME_SLAVE, MINUTE, SECOND_MS, Round
from tests.swarm.test_stand_in_round import play as play
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit


class Ledger:
    """Keeps the tasks filed on it, each held to the ledger's own rules for a new task."""

    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.refuses = False

    def task(self, slug: str, task: str) -> dict[str, Any] | None:
        return self.tasks.get(task)

    def add_task(self, slug: str, fields: dict[str, Any], by: str) -> None:
        if self.refuses:
            raise RuntimeError("the ledger is away")
        assert (slug, by, fields["task"] in self.tasks) == ("sw", "swarm", False)
        ledger_tasks.check({"op": "task_add", "by": by, **fields})
        self.tasks[fields["task"]] = fields


class Desk:
    """The workstation of the round, whose reports name when it started."""

    def __init__(self, play: Round) -> None:
        self.play, self.ledger, self.started = play, Ledger(), 0
        self.beat()

    def beat(self) -> None:
        self.play.beat()
        raw = self.play.store.redis.get(reports.key("root"))
        if raw and self.started:
            self.play.store.redis.set(reports.key("root"), json.dumps({**json.loads(raw), "started_at": self.started}))

    def after(self, ms: int) -> None:
        self.play.now.ms += ms
        self.beat()

    def check(self) -> list[str]:
        play = self.play
        return restart_check.run("sw", play.store.config("sw"), play.store, self.ledger, play.now.ms)

    def restarts(self, away: int = 5 * MINUTE, without: tuple[str, ...] = ()) -> list[str]:
        """Off for ``away``, then back with every agent but ``without``, and read by the first pass."""
        self.play.lose("root")
        self.play.now.ms += away
        self.play.on["root"] = [agent for agent in self.play.on["root"] if agent.name not in without]
        self.started = self.play.now.ms - 30 * SECOND_MS
        self.play.beating.add("root")
        self.beat()
        return self.check()

    def settles(self) -> list[str]:
        self.after(restart_check.SETTLE_MS)
        return self.check()

    def filed(self) -> str:
        [task] = self.ledger.tasks.values()
        return str(task["description"])


@pytest.fixture
def desk(play: Round, monkeypatch: pytest.MonkeyPatch) -> Desk:
    monkeypatch.setattr("time.time_ns", lambda: play.now.ms * 1_000_000)
    found = Desk(play)
    assert found.check() == []
    return found


@pytest.mark.feature("workstation-restart-check")
def test_a_restart_after_which_all_came_back_files_nothing(desk: Desk) -> None:
    [line] = desk.restarts()
    assert "restarted" in line
    desk.after(restart_check.SETTLE_MS - 1)
    assert desk.check() == []
    desk.after(1)
    assert desk.check() == ["everything came back after the restart of hive root"]
    desk.after(MINUTE)
    assert (desk.check(), desk.ledger.tasks) == ([], {})


@pytest.mark.feature("workstation-restart-check")
def test_an_agent_that_did_not_come_back_is_filed_once(desk: Desk) -> None:
    lost = desk.play.slave.name
    desk.restarts(without=(lost,))
    [line] = desk.settles()
    assert "1 failures" in line
    assert f"1) {lost} ran there before" in desk.filed()
    desk.after(MINUTE)
    assert (desk.check(), len(desk.ledger.tasks)) == ([], 1)


@pytest.mark.feature("workstation-restart-check")
@pytest.mark.parametrize("state", ["finished", "awaiting-decision", "fenced", "retiring"])
def test_an_agent_that_ended_or_waits_for_a_decision_is_no_failure(desk: Desk, state: str) -> None:
    desk.play.store.put_agent("sw", replace(desk.play.slave, state=state))
    desk.restarts(without=(desk.play.slave.name,))
    assert desk.settles() == ["everything came back after the restart of hive root"]


@pytest.mark.feature("workstation-restart-check")
def test_a_service_restart_a_short_silence_and_a_corrected_clock_are_no_restart(desk: Desk) -> None:
    desk.play.lose("root")
    desk.after(2 * MINUTE)
    assert desk.check() == []
    desk.play.beating.add("root")
    desk.beat()
    assert desk.check() == []
    desk.started = json.loads(desk.play.store.redis.get(reports.key("root")))["started_at"] + MINUTE
    desk.beat()
    assert desk.check() == []
    assert "back" not in restart_check.kept.read(desk.play.store, "sw", restart_check.KEY)[restart_check.HOME]


@pytest.mark.feature("workstation-restart-check")
def test_a_front_door_that_is_gone_or_stood_in_for_is_named(desk: Desk) -> None:
    desk.restarts(without=(desk.play.front.name,))
    desk.settles()
    assert "the front door seat has no working master" in desk.filed()


@pytest.mark.feature("workstation-restart-check")
def test_a_stand_in_that_still_acts_is_named(desk: Desk) -> None:
    desk.restarts()
    record = stand_in.current(desk.play.store.redis, "sw")
    to = stand_in.Candidate("master-2@sw", "spare")
    assert stand_in.open_record(desk.play.store.redis, "sw", record.epoch, to, "root", "silent", desk.play.now.ms)
    desk.settles()
    assert "master-2@sw still does the front door's duties" in desk.filed()


@pytest.mark.feature("workstation-restart-check")
def test_a_seat_cron_with_a_slot_and_no_firing_is_named(desk: Desk) -> None:
    on = seat_crons.document(desk.play.store, "sw")
    texts = {cron.name: cron.prompt.format(slug="sw", repo="repo", master=FRONT) for cron in seat_crons.CRONS}
    for cron in seat_crons.CRONS:
        seat, owner = (FRONT, seat_crons.SAFETY_OWNER) if cron.master else (HOME_SLAVE, seat_crons.OWNER)
        commands.add_cron(
            on, owner, InboxSlot(seat), texts[cron.name], expression=cron.expression, now=desk.play.now.ms / 1000
        )
    desk.play.lose("root")
    for _ in range(61):
        desk.play.now.ms += MINUTE
        desk.play.beat()
        seat_crons.fire(desk.play.store, "sw", desk.play.now.ms / 1000)
    inbox = InboxStore(desk.play.store.redis)
    opening = seat_crons.CRONS[1].prompt.partition("{")[0]
    [nudge] = [item for item in inbox.open_items(FRONT) if item.text.startswith(opening)]
    desk.play.store.redis.zrem(inbox.key("address", FRONT), nudge.id)
    desk.restarts(away=0)
    desk.settles()
    assert "failures. 1) the seat cron safety-nudge did not fire at 15 January 08:17 UTC. Prove" in desk.filed()


@pytest.mark.feature("workstation-restart-check")
def test_a_swarm_without_the_standing_crons_misses_none(desk: Desk) -> None:
    desk.restarts(away=90 * MINUTE)
    assert desk.settles() == ["everything came back after the restart of hive root"]


@pytest.mark.feature("workstation-restart-check")
def test_a_status_mail_past_its_check_is_named(desk: Desk) -> None:
    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    at = desk.play.now.ms / 1000
    repo = Path(desk.play.store.config("sw").repo).name
    progress_email.change(
        desk.play.store, repo, Path.home(), lambda record: progress_email.settings(record, settings, at)
    )
    desk.restarts(away=10 * 60 * MINUTE)
    desk.settles()
    assert "the status mail due at the check of" in desk.filed()


@pytest.mark.feature("workstation-restart-check")
def test_a_status_mail_overdue_before_the_restart_is_not_blamed_on_it(desk: Desk) -> None:
    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    at = desk.play.now.ms / 1000
    repo = Path(desk.play.store.config("sw").repo).name
    progress_email.change(
        desk.play.store, repo, Path.home(), lambda record: progress_email.settings(record, settings, at)
    )
    desk.after(5 * 60 * MINUTE)
    assert desk.check() == []
    desk.restarts()
    assert desk.settles() == ["everything came back after the restart of hive root"]


@pytest.mark.feature("workstation-restart-check")
def test_a_second_restart_before_the_reading_waits_again_and_keeps_the_first_sight(desk: Desk) -> None:
    desk.restarts(without=(desk.play.slave.name,))
    since = restart_check.kept.read(desk.play.store, "sw", restart_check.KEY)[restart_check.HOME]["since"]
    desk.after(10 * MINUTE)
    assert desk.check() == []
    [line] = desk.restarts()
    assert "restarted" in line
    known = restart_check.kept.read(desk.play.store, "sw", restart_check.KEY)[restart_check.HOME]
    assert (known["since"], known["back"]) == (since, desk.play.now.ms)
    desk.settles()
    assert len(desk.ledger.tasks) == 1


@pytest.mark.feature("workstation-restart-check")
def test_a_filing_the_ledger_refused_is_tried_again_and_a_cut_pass_files_no_second_task(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.restarts(without=(desk.play.slave.name,))
    desk.ledger.refuses = True
    with pytest.raises(RuntimeError, match="away"):
        desk.settles()
    desk.ledger.refuses = False

    def cut(*_: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as at, pytest.raises(KeyboardInterrupt):
        at.setattr(restart_check.kept, "write", cut)
        desk.check()
    assert "filed" in desk.check()[0]
    assert len(desk.ledger.tasks) == 1


@pytest.mark.feature("workstation-restart-check")
def test_the_live_check_refuses_a_restart_nobody_reads_and_a_title_the_ledger_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import restart_filed
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["restart-files-what-failed"] is restart_filed.files_once
    assert restart_filed.files_once()
    with monkeypatch.context() as at:
        at.setattr(restart_check, "failures", lambda *_given: [])
        assert not restart_filed.files_once()
    monkeypatch.setattr(restart_check, "_day", restart_check._clock)
    with pytest.raises(ValueError, match="clock time"):
        restart_filed.files_once()
