"""The collector of the failover grader fills a stand in record from the store alone, over a full round, and only reads."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.record_commands import READS
from scripts.inbox.store import InboxStore
from scripts.packaging.failover_evidence import EvidenceError, collect, grade, main
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import fencing, idle, progress_email, seat_crons
from scripts.swarm import store as swarm_store
from scripts.swarm.store import MASTER, SLAVE, AgentRecord
from tests.swarm.test_managed_index import archive_reads
from tests.swarm.test_master_recovery import patient_steps as patient_steps
from tests.swarm.test_stand_in_round import FRONT, HOME_SLAVE, MINUTE, SECOND, SECOND_MS, SECOND_SLAVE, Round
from tests.swarm.test_stand_in_round import play as play
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit

FRAME = {"multi", "exec", "watch", "unwatch"}


@pytest.fixture
def evidence(play: Round, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(swarm_store, "connect", lambda: play.store)
    monkeypatch.setattr("time.time_ns", lambda: play.now.ms * 1_000_000)
    return tmp_path / "evidence.json"


def install(play: Round) -> None:
    on = seat_crons.document(play.store, "sw")
    for cron in seat_crons.CRONS:
        owner, seat = (seat_crons.SAFETY_OWNER, FRONT) if cron.master else (seat_crons.OWNER, HOME_SLAVE)
        text = cron.prompt.format(slug="sw", repo="repo", master=FRONT)
        commands.add_cron(on, owner, InboxSlot(seat), text, expression=cron.expression, now=play.now.ms / 1000)


def pass_minutes(play: Round, minutes: int) -> None:
    """Every minute the hives beat, the due crons fire and the acting pair takes its mail."""
    for _ in range(minutes):
        play.after(MINUTE)
        seat_crons.fire(play.store, "sw", play.now.ms / 1000)
        inbox = InboxStore(play.store.redis)
        for seat, agent in ((SECOND, play.second), (SECOND_SLAVE, play.second_slave)):
            for item in inbox.open_items(seat):
                inbox.deliver(item.id, agent.name)


def leave(kept: progress_email.Record, at: float, by: tuple[str, str] | None) -> None:
    """Record the approved email as sent."""
    report: dict[str, Any] = {"left": 1, "commits": [], "digest": "d1", "message_id": "m1"}
    kept["history"]["pending"] = {**report, "review": None}
    progress_email.sent(kept, report, at, by)


def outage(play: Round, evidence: Path, named: bool = True) -> dict[str, Any]:
    """The workstation goes, master two acts for an hour, mails and answers a typed line, and the workstation returns."""
    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    progress_email.change(play.store, "repo", Path.home(), lambda kept: progress_email.settings(kept, settings, 0))
    install(play)
    play.run()
    collect(evidence, "before", "sw")
    play.lose("root")
    play.after(301 * SECOND_MS)
    play.run()
    pass_minutes(play, 45)
    by = (SECOND_SLAVE, play.second_slave.name) if named else None
    progress_email.change(play.store, "repo", Path.home(), lambda kept: leave(kept, play.now.ms / 1000, by))
    idle.prompted(play.store.redis, "sw", play.second.name, play.now.ms)
    idle.answered(play.store.redis, "sw", play.second.name, play.now.ms + SECOND_MS)
    play.after(MINUTE)
    collect(evidence, "during", "sw", "it answered on the phone")
    pass_minutes(play, 30)
    play.beating.add("root")
    for _ in range(4):
        play.after(15 * SECOND_MS)
        play.run()
    play.after(15 * SECOND_MS)
    collect(evidence, "after", "sw")
    return json.loads(evidence.read_text())


@pytest.mark.feature("stand-in-evidence")
def test_a_full_round_read_from_the_store_is_accepted(play: Round, evidence: Path) -> None:
    result = grade(outage(play, evidence), live=True)
    assert (result["accepted"], result["not_due"], result["acted"]) == (True, [], [SECOND])
    assert (result["mail"], result["phone"]) == (SECOND_SLAVE, SECOND)
    assert set(result["crons"]) == {cron.name for cron in seat_crons.CRONS}


def next_front_door(play: Round, on: str) -> None:
    """The front door seat and its slave's get a new session on the hive, as the tick launches them."""
    play.on[on] = []
    for seat, lane in ((FRONT, MASTER), (HOME_SLAVE, SLAVE)):
        name, now = play.store.next_name("sw", lane), play.now.ms
        record = AgentRecord(name, lane, lane, seat=seat, hive=on, started_at=now, launched_at=now)
        last = play.store.execution_occupants("sw")[seat].execution_id
        placed = replace(record, runtime_target={"host_id": on})
        play.on[on].append(play.store.start_execution("sw", placed, last))
        play.store.seats.occupy(seat, name, now)


def lone_outage(play: Round, evidence: Path) -> dict[str, Any]:
    """The workstation goes while the front door is the only master; the next front door starts on hive spare, works for
    three quarters of an hour, hands off, and the one after it starts on the workstation."""
    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    progress_email.change(play.store, "repo", Path.home(), lambda kept: progress_email.settings(kept, settings, 0))
    install(play)
    for agent in (play.second, play.second_slave):
        play.store.put_agent("sw", replace(agent, state="finished"))
    play.on["spare"] = []
    play.beat()
    collect(evidence, "before", "sw", state="failover")
    play.lose("root")
    play.after(250 * SECOND_MS)
    collect(evidence, "during", "sw")
    play.after(51 * SECOND_MS)
    assert play.fail_over() == [f"moved master {play.front.name} off lost hive root"]
    next_front_door(play, "spare")
    front, slave = play.on["spare"]
    for minute in range(45):
        play.after(MINUTE)
        seat_crons.fire(play.store, "sw", play.now.ms / 1000)
        inbox = InboxStore(play.store.redis)
        for seat, agent in ((FRONT, front), (HOME_SLAVE, slave)):
            for item in inbox.open_items(seat):
                inbox.deliver(item.id, agent.name)
        if minute == 30:
            at = play.now.ms / 1000
            progress_email.change(
                play.store, "repo", Path.home(), lambda kept: leave(kept, at, (HOME_SLAVE, slave.name))
            )
    collect(evidence, "during", "sw")
    for agent in (front, slave):
        play.store.put_agent("sw", replace(agent, state="finished"))
    play.on["spare"], play.on["root"] = [], []
    play.beating.add("root")
    play.after(SECOND_MS)
    collect(evidence, "during", "sw")
    play.after(SECOND_MS)
    next_front_door(play, "root")
    play.after(SECOND_MS)
    collect(evidence, "after", "sw")
    return json.loads(evidence.read_text())


@pytest.mark.feature("stand-in-evidence")
def test_a_lone_front_door_replaced_on_another_hive_is_read_from_the_store_and_graded(
    play: Round, evidence: Path
) -> None:
    record = lone_outage(play, evidence)
    assert [(launch["seat"], launch["hive"]) for launch in record["launches"]] == [(FRONT, "spare"), (FRONT, "root")]
    assert all(launch["seated_at"] == launch["at"] for launch in record["launches"])
    result = grade(record, live=True)
    assert (result["accepted"], result["not_due"], result["not_seen"]) == (False, [], ["phone"])
    assert (result["acted"], result["mail"]) == ([FRONT], HOME_SLAVE)
    assert all(result["crons"].values())


@pytest.mark.feature("status-mail-keeps-sender")
def test_the_reading_names_the_seat_session_and_hive_that_sent_the_mail(play: Round, evidence: Path) -> None:
    record = outage(play, evidence)
    sender = {"seat": SECOND_SLAVE, "name": play.second_slave.name, "hive": "spare"}
    assert record["before"]["mail"]["sender"] is None
    assert [reading["mail"]["sender"] for reading in (*record["during"], record["after"])] == [sender, sender]
    record["crons"]["progress-email"] = {"slots": [], "receipts": []}
    assert grade(record, live=True)["mail"] == SECOND_SLAVE


@pytest.mark.feature("status-mail-keeps-sender")
def test_a_mail_recorded_without_its_sender_is_still_graded_from_the_due_check(play: Round, evidence: Path) -> None:
    record = outage(play, evidence, named=False)
    assert record["after"]["mail"]["sender"] is None
    result = grade(record, live=True)
    assert (result["accepted"], result["mail"]) == (True, SECOND_SLAVE)


@pytest.mark.feature("stand-in-evidence")
def test_a_launch_a_second_firing_and_an_unknown_one_are_seen_in_the_store(play: Round, evidence: Path) -> None:
    from scripts.packaging import stand_in_evidence
    from tests.swarm.test_master_hive_failover import seated

    record = outage(play, evidence)
    inbox = InboxStore(play.store.redis, scheduler_cron=True)
    nudge = next(cron for cron in seat_crons.CRONS if cron.master)
    text = nudge.prompt.format(slug="sw", repo="repo", master=FRONT)
    for body in (text, text, "a text of no standing cron"):
        inbox.send(seat_crons.SAFETY_OWNER, SECOND, body)
    launched = seated(play.store, "master-3", on="spare", started_at=play.now.ms, launched_at=play.now.ms)
    play.after(SECOND_MS)
    stand_in_evidence.add(record, "after", play.store)
    assert launched.name in {launch["name"] for launch in record["launches"]}
    slots = [receipt["slot"] for receipt in record["crons"][nudge.name]["receipts"]]
    assert len(slots) > len(set(slots))
    assert len(record["unnamed_crons"]) == 1
    with pytest.raises(EvidenceError, match="launched during the outage"):
        grade(record, live=True)


@pytest.mark.feature("stand-in-evidence")
def test_a_reading_sends_the_store_only_reads(play: Round, evidence: Path) -> None:
    outage(play, evidence)
    seen: set[str] = set()
    server: Any = play.store.redis.server
    server.on_command = lambda *command: seen.add(str(command[0]).lower())
    collect(evidence, "after", "sw")
    assert seen and seen <= READS | FRAME


@pytest.mark.feature("stand-in-evidence")
def test_a_reading_loads_no_archive_and_still_finds_a_front_door_that_came_and_went(
    play: Round, evidence: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record, swarm = lone_outage(play, evidence), play.store
    away = [launch["name"] for launch in record["launches"] if launch["hive"] == "spare"]
    for name in (*away, record["after"]["mail"]["sender"]["name"]):
        assert swarm.drop_agent("sw", name)
    assert swarm.execution_registry.archive("sw") >= 2
    fencing.migrate_records(swarm, "sw", writers_upgraded=True)
    reads = archive_reads(monkeypatch)
    collect(evidence, "after", "sw")
    again = json.loads(evidence.read_text())
    assert again == record
    assert away and reads == []


@pytest.mark.feature("stand-in-evidence")
def test_the_live_check_fails_once_the_grader_lets_two_seats_act(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import stand_in_graded
    from scripts.packaging import failover_evidence

    assert stand_in_graded.main() == 0
    monkeypatch.setattr(failover_evidence, "grade", lambda _record: {"accepted": True})
    assert stand_in_graded.main() == 1


@pytest.mark.feature("stand-in-evidence")
def test_the_command_reads_a_swarm_into_the_file_and_refuses_another(
    play: Round, evidence: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(EvidenceError, match="^the before reading comes before the during reading$"):
        collect(evidence, "during", "sw")
    monkeypatch.setattr("sys.argv", ["failover_evidence", str(evidence), "--read", "before", "--swarm", "sw"])
    main()
    assert json.loads(capsys.readouterr().out)["seat"] == FRONT
    with pytest.raises(EvidenceError, match="holds no outage record of swarm other"):
        collect(evidence, "during", "other")
    monkeypatch.setattr("sys.argv", ["failover_evidence", str(evidence), "--read", "before"])
    with pytest.raises(SystemExit):
        main()


@pytest.mark.feature("stand-in-evidence")
def test_the_command_names_the_state_and_marks_a_drill(
    play: Round, evidence: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read = ["failover_evidence", str(evidence), "--read", "before", "--swarm", "sw"]
    monkeypatch.setattr("sys.argv", [*read, "--state", "failover", "--drill"])
    main()
    assert json.loads(capsys.readouterr().out)["seat"] == FRONT
    record = json.loads(evidence.read_text())
    assert (record["scenario"], record["source"]) == ("failover", "drill")
    collect(evidence, "during", "sw")
    assert json.loads(evidence.read_text())["scenario"] == "failover"
