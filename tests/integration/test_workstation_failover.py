import importlib.util
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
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
        "shared": ["cluster", "nats", "redis"],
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


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_fixture_host_keeps_its_lease_while_it_waits_for_the_next_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "LEASE_SECONDS", lease.LEASE_SECONDS)
    spec = importlib.util.spec_from_file_location(
        "failover_host", Path(__file__).with_name("workstation_failover") / "host.py"
    )
    assert spec is not None and spec.loader is not None
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    host.shorten_lease()
    now = [1000.0]
    clock = SimpleNamespace(time=lambda: now[0], sleep=lambda seconds: now.append(now.pop() + seconds))
    monkeypatch.setattr(host, "time", clock)
    monkeypatch.setattr(lease, "time", clock)
    bus = open_bus(BusConfig())
    try:
        state = bus.state("scheduler")
        held = lease.acquire(state, "entries")
        host.wait_until_due(state, held, 1060.0)
        assert 1060.0 <= now[0] < 1061.0
        lease.verify_lease(state, held)
        assert lease.LEASE_SECONDS == 30
    finally:
        bus.close()
