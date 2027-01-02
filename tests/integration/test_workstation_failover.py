import importlib.util
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from threading import Semaphore
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.packaging.failover_evidence import EvidenceError, grade, inventory, main
from scripts.scheduler import lease
from scripts.swarm import seat_crons


def transcript() -> dict[str, Any]:
    rows = [
        {
            "duty": duty,
            "status": "unproven",
            "host": "vm",
            "source": "fixture",
            "command": "independent host probe",
            "output": "live observation required",
            "at": 1.0,
            "details": {},
        }
        for duty in inventory()
    ]
    return {"scenario": "silence", "lease_seconds": 30.0, "launch_seconds": 10.0, "elapsed": 1.0, "rows": rows}


def row(record: dict[str, Any], duty: str) -> dict[str, Any]:
    return next(value for value in record["rows"] if value["duty"] == duty)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_complete_checklist_retains_unproven_live_boundaries() -> None:
    record = transcript()
    result = grade(record)
    assert result["accepted"] is False
    assert result["unproven"] == sorted(inventory())
    assert len([name for name in inventory() if name.startswith("cron:")]) == len(seat_crons.CRONS)
    assert {"service:brain", "service:serena", "merge", "master:master-2"} <= set(inventory())
    with pytest.raises(EvidenceError, match="unproven"):
        grade(record, live=True)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("change", ["missing", "duplicate", "unknown"])
def test_incomplete_or_ambiguous_checklist_fails(change: str) -> None:
    record = transcript()
    if change == "missing":
        record["rows"].pop()
    elif change == "duplicate":
        record["rows"].append(deepcopy(record["rows"][0]))
    else:
        record["rows"][0]["duty"] = "undeclared"
    with pytest.raises(EvidenceError, match="inventory"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("fault", ["rows", "row", "details"])
def test_malformed_evidence_is_refused(fault: str) -> None:
    record = transcript()
    if fault == "rows":
        record["rows"] = None
    elif fault == "row":
        record["rows"][0] = None
    else:
        record["rows"][0]["details"] = "invalid"
    with pytest.raises(EvidenceError, match="inventory|details"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("service", ["brain", "serena"])
def test_fixture_offered_as_live_service_is_refused(service: str) -> None:
    record = transcript()
    row(record, f"service:{service}").update(status="passed")
    with pytest.raises(EvidenceError, match="fixture.*live"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_local_path_receipt_cannot_pass_after_workstation_loss() -> None:
    record = transcript()
    row(record, "payloads").update(
        status="passed", source="observed", details={"path": "/workstation/payload", "receipt": "completed"}
    )
    with pytest.raises(EvidenceError, match="workstation"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_stale_dispatch_receipt_is_refused() -> None:
    record = transcript()
    row(record, "scheduler").update(
        status="passed", source="observed", details={"holder": "old", "dispatch_token": "old", "current_token": "new"}
    )
    with pytest.raises(EvidenceError, match="stale lease"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_cron_listing_cannot_substitute_for_payload_receipt() -> None:
    record = transcript()
    row(record, "cron:progress-email").update(status="passed", source="observed", details={"occurrence": "due"})
    with pytest.raises(EvidenceError, match="receipt"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_recovery_budget_is_enforced() -> None:
    record = transcript()
    record["elapsed"] = record["lease_seconds"] + record["launch_seconds"] + 1
    with pytest.raises(EvidenceError, match="budget"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("service", ["ledger", "bus", "herdr"])
def test_service_rows_require_actual_receipts(service: str) -> None:
    record = transcript()
    row(record, f"service:{service}").update(status="passed", source="observed")
    with pytest.raises(EvidenceError, match="service receipt"):
        grade(record)


def observed_contract() -> dict[str, Any]:
    record = transcript()
    row(record, "scheduler").update(
        status="passed",
        source="observed",
        details={"holder": "vm", "seat": "master@sw", "dispatch_token": "current", "current_token": "current"},
    )
    record["isolation"] = {
        "shared": ["cluster", "nats"],
        "writable_mounts": [],
        "workstation": "killed and disconnected",
    }
    record["seat_replies"] = [{"seat": seat, "receipt": seat, "probe": seat} for seat in ("master", "master-2")]
    return record


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("mount", "writable mount"),
        ("reachability", "contradictory workstation reachability"),
        ("seat", "missing both seat replies"),
        ("drain", "drain: source must remain reachable"),
        ("death", "scheduler death: missing killed holder receipt"),
        ("return", "stale return: missing fence and lease refusal"),
    ],
)
def test_scenario_evidence_cannot_be_omitted_or_contradicted(fault: str, reason: str) -> None:
    record = observed_contract()
    if fault == "mount":
        record["isolation"]["writable_mounts"] = ["/workstation"]
    elif fault == "reachability":
        record["isolation"]["workstation"] = "reachable"
    elif fault == "seat":
        record["seat_replies"].pop()
    else:
        record["scenario"] = {"drain": "drain", "death": "scheduler-death", "return": "stale-return"}[fault]
        if fault != "return":
            record["isolation"]["workstation"] = "reachable"
    with pytest.raises(EvidenceError, match=reason):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_complete_observed_contract_keeps_live_activation_unproven() -> None:
    record = observed_contract()
    assert grade(record)["accepted"] is False
    with pytest.raises(EvidenceError, match="fixture.*live"):
        grade(record, live=True)


def proven(scenario: str) -> dict[str, Any]:
    record = observed_contract()
    record.update(scenario=scenario, lease_seconds=30, launch_seconds=10)
    if scenario in ("drain", "scheduler-death"):
        record["isolation"]["workstation"] = "reachable"
    if scenario == "drain":
        record["drain"] = {
            "source_reachable": True,
            "host_reachable": True,
            "receipts": ["first", "second"],
            "orders": ["first", "second"],
        }
    if scenario == "scheduler-death":
        record["death"] = {"running": False, "container": "holder", "lease": {"pid": 7}}
    if scenario == "stale-return":
        record["return"] = {"fenced": ["first", "second"], "stale_lease": "refused"}
    for entry in record["rows"]:
        entry.update(status="passed", source="live")
        if entry["duty"] != "scheduler":
            entry["details"] = {"receipt": entry["duty"]}
        if entry["duty"].startswith("cron:"):
            entry["details"].update(occurrence="due", payload_sha256="digest", disposition="isolated")
    row(record, "merge")["details"].update(url="url", merged_at="then", head="head", merge_commit="commit")
    return record


def refusal(record: dict[str, Any], live: bool = True) -> str:
    with pytest.raises(EvidenceError) as caught:
        grade(record, live=live)
    return str(caught.value)


MINUTE_MS = 60_000
EIGHT = 1_800_000_000_000
FRONT, SECOND, SECOND_SLAVE, HOME_SLAVE = "master@sw", "master-2@sw", "slave-2@sw", "slave@sw"


def after_eight(minutes: float) -> int:
    return int(EIGHT + minutes * MINUTE_MS)


def stand_in_reading(minutes: float, seat: str, epoch: int, hive: str, **changes: Any) -> dict[str, Any]:
    home = seat == FRONT
    return {
        "at": after_eight(minutes),
        "seat": seat,
        "epoch": epoch,
        "hive": hive,
        "front_sessions": ["root"] if home else [],
        "acting_sessions": [hive],
        "may_act": [seat],
        "masters": {FRONT: "root", SECOND: "spare"} if home else {SECOND: "spare"},
        "mail": {"sent_at": after_eight(-200), "due_at": after_eight(40)},
        "phone": None,
        **changes,
    }


def stand_in_receipt(slot: int, seat: str, hive: str = "spare", after: int = 5_000) -> dict[str, Any]:
    taken = [{"at": slot + after, "name": seat, "seat": seat, "hive": hive}]
    return {"id": str(slot), "slot": slot, "at": slot + 1000, "address": seat, "given_back": False, "taken": taken}


def stood_in() -> dict[str, Any]:
    """The workstation is gone from 08:05; master two acts from 08:10 to 09:20 and its slave mails at 08:44."""
    crons: dict[str, Any] = {}
    for cron in seat_crons.CRONS:
        minutes = [int(minute) for minute in cron.expression.split()[0].split(",")]
        slots = sorted(after_eight(hour + minute) for hour in (0, 60) for minute in minutes if hour + minute < 90)
        taker = SECOND if cron.master else SECOND_SLAVE
        receipts = [stand_in_receipt(slot, taker) for slot in slots if slot < after_eight(80)]
        crons[cron.name] = {"slots": slots, "receipts": receipts}
    phone = {"seat": SECOND, "hive": "spare", "receipt": "it answered 47 open tasks", "talks": True}
    mail = {"sent_at": after_eight(44), "due_at": after_eight(284)}
    return {
        "scenario": "stand-in",
        "slug": "sw",
        "source": "live",
        "before": stand_in_reading(0, FRONT, 4, "root"),
        "during": [
            stand_in_reading(15, SECOND, 5, "spare"),
            stand_in_reading(50, SECOND, 5, "spare", mail=mail, phone=phone),
        ],
        "after": stand_in_reading(90, FRONT, 7, "root", mail=mail),
        "history": [
            {"seat": "master-3@sw", "hive": "old", "epoch": 2, "at": after_eight(-9000)},
            {"seat": FRONT, "hive": "root", "epoch": 4, "at": after_eight(-8000)},
            {"seat": SECOND, "hive": "spare", "epoch": 5, "at": after_eight(10)},
            {"seat": FRONT, "hive": "root", "epoch": 7, "at": after_eight(80)},
        ],
        "launches": [
            {"seat": SECOND, "name": "successor", "hive": "spare", "at": after_eight(40)},
            {"seat": FRONT, "name": "home again", "hive": "root", "at": after_eight(78)},
        ],
        "crons": crons,
        "unnamed_crons": [],
    }


@pytest.mark.feature("stand-in-evidence")
def test_a_good_stand_in_record_is_accepted() -> None:
    assert grade(stood_in(), live=True) == {
        "accepted": True,
        "not_due": [],
        "not_seen": [],
        "acted": [SECOND],
        "crons": {"progress-email": 3, "safety-nudge": 2, "resource-check": 2, "completion-check": 3},
        "mail": SECOND_SLAVE,
        "phone": SECOND,
    }


@pytest.mark.feature("stand-in-evidence")
def test_what_had_no_slot_is_named_as_not_due_and_never_passes() -> None:
    record = stood_in()
    record["crons"]["safety-nudge"] = {"slots": [after_eight(77), after_eight(85)], "receipts": []}
    result = grade(record, live=True)
    assert (result["accepted"], result["not_due"]) == (False, ["cron:safety-nudge"])
    record = stood_in()
    for reading in (*record["during"], record["after"]):
        reading["mail"] = {"sent_at": None, "due_at": after_eight(300)}
    result = grade(record, live=True)
    assert (result["accepted"], result["not_due"], result["mail"]) == (False, ["mail"], "")


def two_seats(record: dict[str, Any]) -> None:
    record["during"][0]["may_act"] = [SECOND, FRONT]


def two_front_doors(record: dict[str, Any]) -> None:
    record["after"]["front_sessions"] = ["root", "spare"]


def new_front_door(record: dict[str, Any]) -> None:
    record["launches"].append({"seat": FRONT, "name": "new", "hive": "spare", "at": after_eight(20)})


def new_master(record: dict[str, Any]) -> None:
    record["launches"].append({"seat": "master-3@sw", "name": "new", "hive": "spare", "at": after_eight(20)})


def moved_master(record: dict[str, Any]) -> None:
    record["launches"][0]["hive"] = "third"


def seen_front_door(record: dict[str, Any]) -> None:
    record["during"][0]["front_sessions"] = ["spare"]


def twice(record: dict[str, Any]) -> None:
    receipts = record["crons"]["resource-check"]["receipts"]
    receipts.append({**receipts[0], "id": "again"})


def at_home(record: dict[str, Any]) -> None:
    record["crons"]["safety-nudge"]["receipts"][0]["taken"][0].update(seat=FRONT, hive="root")


def on_the_lost_hive(record: dict[str, Any]) -> None:
    record["crons"]["safety-nudge"]["receipts"][0]["taken"][0]["hive"] = "root"


def left_at_home(record: dict[str, Any]) -> None:
    record["crons"]["safety-nudge"]["receipts"][0].update(taken=[], address=FRONT)


def no_receipt(record: dict[str, Any]) -> None:
    record["crons"]["completion-check"]["receipts"] = []


def never_closed(record: dict[str, Any]) -> None:
    del record["history"][-1]


def failed_over(record: dict[str, Any]) -> None:
    record["history"][-1]["epoch"] = record["after"]["epoch"] = 6


def away_from_home(record: dict[str, Any]) -> None:
    record["after"]["hive"] = "spare"


def nobody_home(record: dict[str, Any]) -> None:
    record["after"]["front_sessions"] = []


def nobody_stood_in(record: dict[str, Any]) -> None:
    del record["history"][2:]


def mail_from_home(record: dict[str, Any]) -> None:
    check = stand_in_receipt(after_eight(-17), "slave@sw", "root", 26 * MINUTE_MS)
    record["crons"]["progress-email"]["receipts"].append(check)
    for reading in (*record["during"], record["after"]):
        reading["mail"] = {"sent_at": after_eight(11), "due_at": after_eight(251)}


def mail_not_sent(record: dict[str, Any]) -> None:
    for reading in (*record["during"], record["after"]):
        reading["mail"] = {"sent_at": None, "due_at": after_eight(-30)}


def mail_without_check(record: dict[str, Any]) -> None:
    for receipt in record["crons"]["progress-email"]["receipts"]:
        receipt["taken"][0]["at"] = after_eight(50)


def phone_unbacked(record: dict[str, Any]) -> None:
    record["during"][1]["phone"]["talks"] = False


def two_in_the_acting_seat(record: dict[str, Any]) -> None:
    record["during"][0]["acting_sessions"] = ["spare", "third"]


def no_slot(record: dict[str, Any]) -> None:
    record["crons"]["safety-nudge"]["receipts"][0]["slot"] = None


def no_epoch(record: dict[str, Any]) -> None:
    del record["history"][0]["epoch"]


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (two_seats, "during: more than one acting seat: master-2@sw, master@sw"),
        (two_front_doors, "after: more than one front door session"),
        (new_front_door, "a master was launched during the outage: "),
        (new_master, "a master was launched during the outage: "),
        (moved_master, "a master was launched during the outage: "),
        (seen_front_door, "a master was launched during the outage: master@sw on spare"),
        (twice, "cron resource-check: fired twice in one slot"),
        (at_home, "cron safety-nudge: fired at a silent seat: master@sw on root"),
        (on_the_lost_hive, "cron safety-nudge: fired at a silent seat: master-2@sw on root"),
        (left_at_home, "cron safety-nudge: fired at a silent seat: master@sw"),
        (no_receipt, "cron completion-check: missing receipt"),
        (never_closed, "duties not back after the return"),
        (failed_over, "duties not back after the return"),
        (away_from_home, "duties not back after the return"),
        (nobody_home, "duties not back after the return"),
        (nobody_stood_in, "no master stood in for the front door"),
        (mail_from_home, "mail: sent by slave@sw, which did not act"),
        (mail_not_sent, "mail: due during the outage and not sent"),
        (mail_without_check, "mail: missing sender"),
        (phone_unbacked, "phone: the store does not back the answer seen"),
        (two_in_the_acting_seat, "during: more than one session in the acting seat master-2@sw"),
        (no_slot, "cron safety-nudge: fired with no slot due"),
        (no_epoch, "malformed stand in record: KeyError('epoch')"),
    ],
)
def test_each_stand_in_fault_is_refused_for_its_own_reason(
    fault: Callable[[dict[str, Any]], None], reason: str
) -> None:
    record = stood_in()
    fault(record)
    assert refusal(record).startswith(reason)


def mailed_by(seat: str, hive: str) -> dict[str, Any]:
    """The good record, whose due check slave two took, with that sender in the mail of the outage."""
    record = stood_in()
    for reading in (record["during"][1], record["after"]):
        reading["mail"] = {**reading["mail"], "sender": {"seat": seat, "name": "someone", "hive": hive}}
    return record


@pytest.mark.feature("status-mail-keeps-sender")
def test_the_sender_in_the_record_stands_over_the_due_check() -> None:
    record = mailed_by(SECOND, "spare")
    assert grade(record, live=True)["mail"] == SECOND
    mail_without_check(record)
    assert grade(record, live=True)["mail"] == SECOND


@pytest.mark.feature("status-mail-keeps-sender")
@pytest.mark.parametrize(
    ("seat", "hive", "named"),
    [
        ("slave@sw", "root", "slave@sw"),
        ("slave@sw", "spare", "slave@sw"),
        (SECOND_SLAVE, "root", SECOND_SLAVE),
        ("", "spare", "someone"),
    ],
)
def test_a_sender_in_the_record_that_did_not_act_is_refused(seat: str, hive: str, named: str) -> None:
    assert refusal(mailed_by(seat, hive)) == f"mail: sent by {named}, which did not act"


@pytest.mark.feature("stand-in-evidence")
def test_a_missing_stand_in_reading_is_refused_by_name() -> None:
    for phase in ("before", "during", "after"):
        assert refusal({**stood_in(), phase: None}) == f"{phase}: missing reading"
    assert refusal({**stood_in(), "during": []}) == "during: missing reading"
    for key in ("at", "seat", "epoch", "hive", "front_sessions", "may_act", "masters", "mail", "phone"):
        record = stood_in()
        del record["during"][0][key]
        assert refusal(record) == f"during: missing {key}"
    for key in ("history", "launches"):
        assert refusal({**stood_in(), key: None}) == f"missing {key}"
    unread = "crons: missing reading or a firing no standing cron explains"
    assert refusal({**stood_in(), "crons": None}) == unread
    assert refusal({**stood_in(), "unnamed_crons": ["odd"]}) == unread
    record = stood_in()
    del record["crons"]["safety-nudge"]
    assert refusal(record) == "cron safety-nudge: missing reading"


@pytest.mark.feature("stand-in-evidence")
def test_a_reading_outside_the_outage_does_not_stand_for_one_inside() -> None:
    record = stood_in()
    record["during"] = [stand_in_reading(8, FRONT, 4, "", front_sessions=[], may_act=[])]
    assert refusal(record) == "during: missing reading while another master acts"
    record = stood_in()
    record["during"].reverse()
    assert refusal(record) == "readings out of order"
    record = stood_in()
    record["during"][0].update(seat="master-3@sw", may_act=["master-3@sw"])
    assert refusal(record) == "during: master-3@sw acts on spare against the history"
    record = stood_in()
    record["before"]["front_sessions"] = []
    assert refusal(record) == "before: the front door does not act alone at home"


@pytest.mark.feature("stand-in-evidence")
def test_a_reading_between_the_stamp_and_the_write_of_a_takeover_shows_nobody_acting() -> None:
    record = stood_in()
    early = stand_in_reading(10.01, FRONT, 4, "", front_sessions=[], acting_sessions=[], may_act=[])
    record["during"].insert(0, early)
    assert grade(record, live=True)["accepted"] is True
    early.update(hive="root", may_act=[FRONT])
    assert refusal(record) == "during: master@sw acts on root against the history"


@pytest.mark.feature("stand-in-evidence")
def test_mail_given_back_at_the_return_is_no_silent_seat() -> None:
    record = stood_in()
    late = record["crons"]["completion-check"]["receipts"][-1]
    late.update(taken=[], address="slave@sw", given_back=True)
    assert grade(record, live=True)["accepted"] is True
    late["taken"] = [{"at": after_eight(82), "name": "home", "seat": "slave@sw", "hive": "root"}]
    assert grade(record, live=True)["accepted"] is True


@pytest.mark.feature("stand-in-evidence")
def test_a_stand_in_record_made_by_hand_is_no_live_proof() -> None:
    record = {**stood_in(), "source": "fixture"}
    assert refusal(record) == "stand in: fixture cannot prove live behavior"
    assert grade(record)["accepted"] is True


@pytest.mark.feature("stand-in-evidence")
def test_a_phone_answer_nobody_saw_is_named_and_never_passes() -> None:
    for good in (stood_in, failed_over_alone):
        record = good()
        record["during"][-2 if good is failed_over_alone else -1]["phone"] = None
        result = grade(record, live=True)
        assert (result["accepted"], result["not_seen"], result["phone"]) == (False, ["phone"], "")
        assert result["not_due"] == []


def away_reading(minutes: float, sessions: list[str], hive: str = "spare", **changes: Any) -> dict[str, Any]:
    """A reading of the outage of a lone front door, whose seat stays the acting one."""
    changed = {"front_sessions": sessions, "acting_sessions": sessions, "may_act": [FRONT] * bool(hive), **changes}
    return {
        **stand_in_reading(minutes, FRONT, 4, hive),
        "masters": dict.fromkeys([FRONT] * len(sessions), hive),
        **changed,
    }


def failed_over_alone() -> dict[str, Any]:
    """The workstation is gone from 08:05 with no other master alive. Its front door may not act from 08:09, the next
    one starts on spare at 08:11 and ends at 08:79, and the one after it starts at home at 08:80."""
    record = stood_in()
    for cron in seat_crons.CRONS:
        for receipt in record["crons"][cron.name]["receipts"]:
            seat = FRONT if cron.master else HOME_SLAVE
            receipt["address"] = seat
            receipt["taken"][0].update(seat=seat, name=seat)
    mail = record["after"]["mail"]
    phone = {"seat": FRONT, "hive": "spare", "receipt": "it answered 47 open tasks", "talks": True}
    return {
        **record,
        "scenario": "failover",
        "before": {**record["before"], "masters": {FRONT: "root"}},
        "during": [
            away_reading(10, [], ""),
            away_reading(15, ["spare"]),
            away_reading(50, ["spare"], mail=mail, phone=phone),
            away_reading(79, [], mail=mail),
        ],
        "after": {**away_reading(90, ["root"], "root", mail=mail), "masters": {FRONT: "root"}},
        "history": record["history"][:2],
        "launches": [
            {"seat": FRONT, "name": "away", "hive": "spare", "at": after_eight(12), "seated_at": after_eight(11)},
            {"seat": FRONT, "name": "home again", "hive": "root", "at": after_eight(81), "seated_at": after_eight(80)},
        ],
    }


@pytest.mark.feature("stand-in-evidence")
def test_a_front_door_launched_on_another_hive_while_no_other_master_lived_is_accepted() -> None:
    assert grade(failed_over_alone(), live=True) == {
        "accepted": True,
        "not_due": [],
        "not_seen": [],
        "acted": [FRONT],
        "crons": {"progress-email": 3, "safety-nudge": 2, "resource-check": 2, "completion-check": 3},
        "mail": HOME_SLAVE,
        "phone": FRONT,
    }


def another_alive(record: dict[str, Any]) -> None:
    record["before"]["masters"][SECOND] = "spare"


def stood_in_after_all(record: dict[str, Any]) -> None:
    record["after"]["epoch"] = 6


def second_launched(record: dict[str, Any]) -> None:
    record["launches"].append({"seat": SECOND, "name": "two", "hive": "spare", "at": after_eight(20), "seated_at": 1})


def launched_nowhere(record: dict[str, Any]) -> None:
    record["launches"] = record["launches"][1:]


def never_home(record: dict[str, Any]) -> None:
    record["launches"] = record["launches"][:1]


def away_again(record: dict[str, Any]) -> None:
    record["launches"].append({**record["launches"][0], "name": "again", "seated_at": after_eight(85)})


def stop_not_seen(record: dict[str, Any]) -> None:
    del record["during"][0]


def lease_not_run_out(record: dict[str, Any]) -> None:
    record["during"][0].update(hive="root", may_act=[FRONT])


def new_one_not_seen(record: dict[str, Any]) -> None:
    del record["during"][1:3]


def end_not_seen(record: dict[str, Any]) -> None:
    del record["during"][3]


def both_at_once(record: dict[str, Any]) -> None:
    record["during"][1]["front_sessions"] = ["root", "spare"]


def lost_one_leased_again(record: dict[str, Any]) -> None:
    record["during"][1].update(hive="root")


def lost_one_works_again(record: dict[str, Any]) -> None:
    record["during"][1]["front_sessions"] = ["root"]


def moved_on_unseen(record: dict[str, Any]) -> None:
    moved = {**record["launches"][0], "name": "third", "hive": "third", "seated_at": after_eight(30)}
    record["launches"].append(moved)
    record["during"][2].update(front_sessions=["third"], acting_sessions=["third"], hive="third")


def lost_one_takes_a_cron(record: dict[str, Any]) -> None:
    record["crons"]["safety-nudge"]["receipts"][0]["taken"][0]["hive"] = "root"


def lost_one_mails(record: dict[str, Any]) -> None:
    for reading in (*record["during"][2:], record["after"]):
        reading["mail"] = {**reading["mail"], "sender": {"seat": HOME_SLAVE, "name": "old", "hive": "root"}}


def left_in_the_seat(record: dict[str, Any]) -> None:
    for receipt in record["crons"]["safety-nudge"]["receipts"]:
        receipt["taken"] = []


@pytest.mark.feature("stand-in-evidence")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (another_alive, "before: another master was alive: master-2@sw"),
        (stood_in_after_all, "another master stood in for the front door"),
        (second_launched, "another master was launched during the outage: "),
        (launched_nowhere, "no front door was launched on another hive"),
        (never_home, "duties not back after the return"),
        (away_again, "duties not back after the return"),
        (stop_not_seen, "during: missing reading of the old front door stopped before the next one started"),
        (lease_not_run_out, "during: missing reading of the old front door stopped before the next one started"),
        (new_one_not_seen, "during: missing reading while the new front door acts"),
        (end_not_seen, "during: missing reading of the new front door ended before the one at home started"),
        (both_at_once, "during: more than one front door session"),
        (lost_one_leased_again, "during: the lost front door may act on root"),
        (lost_one_works_again, "during: the lost front door may act on root"),
        (moved_on_unseen, "during: the front door on spare was not seen ended before the one on third"),
        (lost_one_takes_a_cron, "cron safety-nudge: fired at a silent seat: master@sw on root"),
        (lost_one_mails, "mail: sent by slave@sw, which did not act"),
        (left_in_the_seat, "cron safety-nudge: missing receipt"),
    ],
)
def test_each_fault_of_a_launched_front_door_is_refused_for_its_own_reason(
    fault: Callable[[dict[str, Any]], None], reason: str
) -> None:
    record = failed_over_alone()
    fault(record)
    assert refusal(record).startswith(reason)


@pytest.mark.feature("stand-in-evidence")
def test_a_record_of_a_drill_is_graded_and_is_no_live_proof() -> None:
    for good, name in ((stood_in, "stand in"), (failed_over_alone, "failover")):
        record = {**good(), "source": "drill"}
        assert grade(record)["accepted"] is True
        assert refusal(record) == f"{name}: drill cannot prove live behavior"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_inventory_names_every_checklist_duty() -> None:
    assert inventory() == (
        "master:master",
        "master:master-2",
        "login",
        "remote-control",
        "scheduler",
        "payloads",
        "merge",
        "cron:progress-email",
        "cron:safety-nudge",
        "cron:resource-check",
        "cron:completion-check",
        "service:ledger",
        "service:inbox",
        "service:bus",
        "service:brain",
        "service:herdr",
        "service:serena",
    )


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_seat_cron_added_to_the_one_list_becomes_a_required_duty(monkeypatch: pytest.MonkeyPatch) -> None:
    record = proven("silence")
    assert grade(record, live=True)["accepted"] is True
    monkeypatch.setattr(seat_crons, "CRONS", (*seat_crons.CRONS, replace(seat_crons.CRONS[0], name="added-duty")))
    assert "cron:added-duty" in inventory()
    assert refusal(record) == "missing, duplicate or unknown inventory row"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_each_seat_duty_left_out_of_the_evidence_is_refused() -> None:
    names = [cron.name for cron in seat_crons.CRONS]
    assert len(set(names)) == len(names) and all(names)
    for name in names:
        record = proven("silence")
        record["rows"].remove(row(record, f"cron:{name}"))
        assert refusal(record) == "missing, duplicate or unknown inventory row"


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("scenario", ["silence", "drain", "scheduler-death", "fallback", "stale-return"])
def test_complete_live_evidence_is_accepted(scenario: str) -> None:
    record = proven(scenario)
    result = grade(record, live=True)
    assert result == {"accepted": True, "unproven": [], "rows": 17, "budget": 40.0}
    assert isinstance(result["budget"], float)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_recovery_may_use_the_whole_budget_and_no_more() -> None:
    record = proven("silence")
    record["elapsed"] = 40
    assert grade(record, live=True)["accepted"] is True
    record["elapsed"] = 40.5
    assert refusal(record) == "recovery exceeded budget"
    record.update(lease_seconds=0, launch_seconds=0, elapsed=0)
    assert grade(record, live=True)["budget"] == 0


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(
    ("field", "label"),
    [("lease_seconds", "lease budget"), ("launch_seconds", "launch budget"), ("elapsed", "elapsed budget")],
)
@pytest.mark.parametrize("value", [True, None, "1", float("inf"), float("nan"), -1])
def test_unusable_durations_are_refused(field: str, label: str, value: object) -> None:
    record = proven("silence")
    record[field] = value
    assert refusal(record) == f"invalid {label}"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_record_shape_refusals_name_their_cause() -> None:
    assert refusal({**proven("silence"), "scenario": "undeclared"}) == "unknown scenario"
    assert refusal({**proven("silence"), "rows": None}) == "invalid inventory"
    record = proven("silence")
    assert refusal({**record, "rows": [*record["rows"], None]}) == "invalid inventory"
    ambiguous = "missing, duplicate or unknown inventory row"
    assert refusal({**record, "rows": [*record["rows"], record["rows"][0]]}) == ambiguous
    assert refusal({**record, "rows": [*record["rows"][1:], {**record["rows"][0], "duty": "undeclared"}]}) == ambiguous


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"status": "failed"}, "failed or invalid status"),
        ({"host": ""}, "missing provenance"),
        ({"source": ""}, "missing provenance"),
        ({"command": ""}, "missing provenance"),
        ({"output": ""}, "missing provenance"),
        ({"details": None}, "missing details"),
        ({"host": "workstation"}, "workstation dependency"),
        ({"details": {"receipt": "/workstation/payload"}}, "workstation dependency"),
        ({"source": "observed"}, "fixture cannot prove live behavior"),
    ],
)
def test_row_refusals_name_the_duty(change: dict[str, Any], reason: str) -> None:
    record = proven("silence")
    row(record, "payloads").update(change)
    assert refusal(record) == f"payloads: {reason}"


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("path", ["/opt/fixture/workstation_failover/host.py", "/opt/workstation-tools/run"])
def test_a_path_that_only_starts_like_the_workstation_is_accepted(path: str) -> None:
    record = proven("silence")
    row(record, "payloads")["details"]["path"] = path
    assert grade(record, live=True)["accepted"] is True
    row(record, "payloads")["details"]["path"] = "/workstation"
    assert refusal(record) == "payloads: workstation dependency"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_row_timestamp_must_be_a_time() -> None:
    record = proven("silence")
    row(record, "login")["at"] = None
    assert refusal(record) == "invalid login timestamp"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_observed_rows_pass_only_outside_the_live_grade() -> None:
    record = proven("silence")
    row(record, "payloads")["source"] = "observed"
    assert grade(record)["accepted"] is True
    row(record, "login")["source"] = "observed"
    assert refusal(record, live=False) == "login: fixture cannot prove live behavior"


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(
    ("duty", "field", "reason"),
    [
        ("service:ledger", "receipt", "service:ledger: missing service receipt"),
        ("scheduler", "dispatch_token", "scheduler: stale lease dispatch"),
        ("scheduler", "current_token", "scheduler: stale lease dispatch"),
        ("scheduler", "holder", "scheduler: lease holder differs from observing host"),
        ("scheduler", "seat", "scheduler: lease names no seat"),
        ("payloads", "receipt", "payloads: missing payload receipt"),
        ("cron:resource-check", "receipt", "cron:resource-check: missing payload receipt"),
        ("cron:resource-check", "occurrence", "cron:resource-check: incomplete occurrence receipt"),
        ("cron:resource-check", "payload_sha256", "cron:resource-check: incomplete occurrence receipt"),
        ("cron:resource-check", "disposition", "cron:resource-check: incomplete occurrence receipt"),
        ("login", "receipt", "login: missing live receipt"),
        ("merge", "url", "merge: incomplete live merge receipt"),
        ("merge", "merged_at", "merge: incomplete live merge receipt"),
        ("merge", "head", "merge: incomplete live merge receipt"),
        ("merge", "merge_commit", "merge: incomplete live merge receipt"),
    ],
)
def test_each_missing_receipt_field_is_refused(duty: str, field: str, reason: str) -> None:
    record = proven("silence")
    del row(record, duty)["details"][field]
    assert refusal(record) == reason


@pytest.mark.feature("workstation-failover-independent-drill")
def test_absent_dispatch_tokens_do_not_match_each_other() -> None:
    record = proven("silence")
    row(record, "scheduler")["details"] = {"holder": "vm"}
    assert refusal(record) == "scheduler: stale lease dispatch"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_isolation_refusals_name_their_cause() -> None:
    undeclared = "isolation: undeclared shared dependency or writable mount"
    record = proven("silence")
    del record["isolation"]
    assert refusal(record) == undeclared
    for field, value in (("shared", ["redis"]), ("writable_mounts", ["/data"])):
        record = proven("silence")
        record["isolation"][field] = value
        assert refusal(record) == undeclared
    record = proven("silence")
    record["isolation"]["workstation"] = "reachable"
    assert refusal(record) == "isolation: contradictory workstation reachability"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_both_seats_must_reply_exactly_once() -> None:
    record = proven("silence")
    first, second = record["seat_replies"]
    for replies in ([first], [first, first], [first, second, second]):
        assert refusal({**record, "seat_replies": replies}) == "missing both seat replies"
    del record["seat_replies"]
    assert refusal(record) == "missing both seat replies"
    for field in ("receipt", "probe"):
        assert refusal({**record, "seat_replies": [first, {**second, field: ""}]}) == "missing seat reply receipt"


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize(
    ("scenario", "section", "changes", "reason"),
    [
        (
            "drain",
            "drain",
            [{"source_reachable": False}, {"host_reachable": False}],
            "drain: source must remain reachable",
        ),
        (
            "drain",
            "drain",
            [{"receipts": ["first"]}, {"orders": ["first"]}, {"receipts": None}, {"orders": None}],
            "drain: missing orderly handoff receipts",
        ),
        (
            "scheduler-death",
            "death",
            [{"running": True}, {"container": ""}, {"lease": {}}, {"lease": None}],
            "scheduler death: missing killed holder receipt",
        ),
        (
            "stale-return",
            "return",
            [{"fenced": ["first"]}, {"fenced": None}, {"stale_lease": "accepted"}],
            "stale return: missing fence and lease refusal",
        ),
    ],
)
def test_scenario_receipts_are_each_required(
    scenario: str, section: str, changes: list[dict[str, Any]], reason: str
) -> None:
    for change in changes:
        record = proven(scenario)
        record[section] = {key: value for key, value in {**record[section], **change}.items() if value is not None}
        assert refusal(record) == reason


@pytest.mark.feature("workstation-failover-independent-drill")
def test_an_absent_scenario_section_is_refused() -> None:
    for scenario, section, reason in (
        ("drain", "drain", "drain: source must remain reachable"),
        ("scheduler-death", "death", "scheduler death: missing killed holder receipt"),
        ("stale-return", "return", "stale return: missing fence and lease refusal"),
    ):
        record = proven(scenario)
        del record[section]
        assert refusal(record) == reason


@pytest.mark.feature("workstation-failover-independent-drill")
def test_live_grade_lists_every_unproven_duty() -> None:
    record = proven("silence")
    for duty in ("merge", "login"):
        row(record, duty)["status"] = "unproven"
    assert refusal(record) == "unproven: login, merge"
    assert grade(record) == {"accepted": False, "unproven": ["login", "merge"], "rows": 17, "budget": 40.0}


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_command_prints_the_grade_and_honours_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "evidence.json"
    record = proven("silence")
    path.write_text(json.dumps(record))
    monkeypatch.setattr("sys.argv", ["failover_evidence", str(path), "--live"])
    main()
    assert capsys.readouterr().out == '{"accepted": true, "budget": 40.0, "rows": 17, "unproven": []}\n'
    row(record, "login")["status"] = "unproven"
    path.write_text(json.dumps(record))
    with pytest.raises(EvidenceError, match="^unproven: login$"):
        main()
    monkeypatch.setattr("sys.argv", ["failover_evidence", str(path)])
    main()
    assert json.loads(capsys.readouterr().out)["accepted"] is False


def fixture_host() -> Any:
    spec = importlib.util.spec_from_file_location(
        "failover_host", Path(__file__).with_name("workstation_failover") / "host.py"
    )
    assert spec is not None and spec.loader is not None
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_fixture_host_keeps_its_lease_while_it_waits_for_the_next_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "LEASE_SECONDS", lease.LEASE_SECONDS)
    host = fixture_host()
    host.shorten_lease()
    now = [1000.0]
    clock = SimpleNamespace(
        time=lambda: now[0], monotonic=lambda: now[0], sleep=lambda seconds: now.append(now.pop() + seconds)
    )
    monkeypatch.setattr(host, "time", clock)
    monkeypatch.setattr(lease, "time", clock)
    bus = open_bus(BusConfig())
    try:
        state = bus.state("scheduler")
        held = lease.acquire(state, "entries")
        assert host.wait_until_due(state, held, 1060.0) == pytest.approx(60.0)
        assert 1060.0 <= now[0] < 1061.0
        assert host.wait_until_due(state, held, 1060.0) == 0.0
        lease.verify_lease(state, held)
        assert lease.LEASE_SECONDS == 30
    finally:
        bus.close()


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_reported_wait_is_only_what_the_host_slept(monkeypatch: pytest.MonkeyPatch) -> None:
    host = fixture_host()
    passed, stepped = [0.0], [0.0]

    def sleep(seconds: float) -> None:
        passed[0] += seconds

    def slow_renewal(*args: Any) -> None:
        passed[0] += 3
        stepped[0] += 15

    clock = SimpleNamespace(time=lambda: passed[0] + stepped[0], monotonic=lambda: passed[0], sleep=sleep)
    monkeypatch.setattr(host, "time", clock)
    monkeypatch.setattr(host.lease, "renew", slow_renewal)
    assert host.wait_until_due(None, None, 40.0) == 20.0
    assert passed[0] == 26.0


def due_duties(host: Any, slug: str) -> tuple[Any, Any]:
    """A store and its scheduler on host vm with every seat duty due since the epoch's first minute."""
    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.slots import InboxSlot
    from tests.store_double import StoreDouble

    client = StoreDouble()
    scheduler = Scheduler(RedisStateStore(client, "scheduler"), machine="vm")
    for duty in host.crons():
        entry = scheduler.cron(
            owner="failover-observer",
            payload=json.dumps({"duty": duty, "path": __file__}),
            expression="* * * * *",
            now=0.0,
        )
        entry.timeout.connect(InboxSlot(f"master@{slug}"))
        entry.start(now=0.0)
    return client, scheduler


class Beats:
    """The stop event of a renewal whose beats the test gives; its waits end at once when the renewal is stopped."""

    def __init__(self) -> None:
        self.due, self.renewed, self.ended = Semaphore(0), Semaphore(0), False

    def wait(self, seconds: float) -> bool:
        assert seconds == lease.RENEW_SECONDS
        self.due.acquire()
        return self.ended

    def set(self) -> None:
        self.ended = True
        self.due.release()


@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_delivery_that_outlasts_the_lease_keeps_it_by_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "LEASE_SECONDS", lease.LEASE_SECONDS)
    host = fixture_host()
    host.shorten_lease()
    _, scheduler = due_duties(host, "proof-failover")
    beats, now, renew, deliver = Beats(), [119.9], lease.renew, scheduler._deliver
    clock = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])

    def renewed(*args: Any) -> None:
        renew(*args)
        beats.renewed.release()

    def slow(entry_id: str, dispatched_at: float, held: lease.Lease) -> None:
        now[0] += 12
        beats.due.release()
        assert beats.renewed.acquire(timeout=30), "the lease was not renewed during the delivery"
        deliver(entry_id, dispatched_at, held)

    monkeypatch.setattr(host, "time", clock)
    monkeypatch.setattr(lease, "time", clock)
    monkeypatch.setattr(lease, "Event", lambda: beats)
    monkeypatch.setattr(lease, "renew", renewed)
    monkeypatch.setattr(scheduler, "_deliver", slow)
    sent = host.dispatch_scheduler(scheduler)
    assert now[0] - 119.9 > lease.LEASE_SECONDS
    assert set(sent["occurrences"]) == set(host.crons())
    assert sent["dispatch_token"] == sent["current_token"]
    assert beats.ended


@pytest.mark.feature("workstation-failover-independent-drill")
def test_fallback_receives_every_duty_when_dispatch_crosses_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    host = fixture_host()
    config = SimpleNamespace(slug="proof-failover")
    client, scheduler = due_duties(host, config.slug)

    now = [119.9]
    monkeypatch.setattr(host, "time", SimpleNamespace(time=lambda: now[0]))
    deliver = scheduler._deliver

    def cross_minute(entry_id: str, dispatched_at: float, held: lease.Lease) -> None:
        deliver(entry_id, dispatched_at, held)
        now[0] = max(now[0], 120.1)

    monkeypatch.setattr(scheduler, "_deliver", cross_minute)
    first = host.dispatch_scheduler(scheduler)
    assert first["fired"] == len(host.crons())
    assert len(host.receive(client, config)) == len(host.crons())

    now[0] = 120.2
    fallback = host.dispatch_scheduler(scheduler)
    receipts = host.receive(client, config)
    assert fallback["fired"] == len(host.crons())
    assert {receipt["duty"] for receipt in receipts} == set(host.crons())
