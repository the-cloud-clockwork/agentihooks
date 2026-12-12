import pytest

from tests.chaos import audit

CLAIM = "c-{}"


def _offer(t, task):
    return {"t": t, "proc": "chaos", "kind": "offered", "task": task}


def _run(t, hive, task, end):
    return [
        {"t": t, "proc": hive, "kind": "launching", "task": task, "claim": CLAIM.format(task)},
        {"t": t + 10, "proc": hive, "kind": "launched", "task": task, "claim": CLAIM.format(task)},
        {"t": end, "proc": hive, "kind": "exited", "task": task, "claim": CLAIM.format(task)},
        {"t": end + 5, "proc": "hub-a", "kind": "settled", "task": task, "claim": CLAIM.format(task)},
    ]


def _clean():
    records = [_offer(0, "t1"), _offer(0, "t2"), _offer(103_500, "t3")]
    records += [{"t": 1, "proc": "chaos", "kind": "lease", "holder": "hub-a"}]
    records += _run(100, "hive-1", "t1", 0)[:2]
    records += [{"t": 150, "proc": "chaos", "kind": "fault", "fault": "hive-kill", "target": "hive-1"}]
    records += _run(60_000, "hive-2", "t1", 66_000)
    records += _run(200, "hive-2", "t2", 6_000)
    records += [{"t": 100_000, "proc": "chaos", "kind": "window-end", "fault": "hive-kill"}]
    records += [{"t": 100_001, "proc": "chaos", "kind": "fault", "fault": "nats-restart", "target": "nats"}]
    records += [{"t": 103_000, "proc": "chaos", "kind": "fault-cleared", "fault": "nats-restart"}]
    records += _run(104_000, "hive-2", "t3", 110_000)
    records += [{"t": 200_000, "proc": "chaos", "kind": "window-end", "fault": "nats-restart"}]
    records += [{"t": 200_001, "proc": "chaos", "kind": "fault", "fault": "hub-kill", "target": "hub-a"}]
    records += [{"t": 200_002, "proc": "chaos", "kind": "lease", "holder": None}]
    records += [{"t": 215_000, "proc": "chaos", "kind": "lease", "holder": "hub-b"}]
    records += [{"t": 215_500, "proc": "hub-b", "kind": "settled", "task": "t3", "claim": "c-late"}]
    records += [{"t": 300_000, "proc": "chaos", "kind": "window-end", "fault": "hub-kill"}]
    return records


def _report(records):
    return audit.report(sorted(records, key=lambda record: record["t"]))


def test_a_clean_run_meets_the_contract_with_every_reclaim_measured():
    found = _report(_clean())
    reclaims = [window["reclaim"] for window in found["windows"]]
    assert found["contract_met"], found
    assert reclaims[0] == {"tasks": {"t1": 59.86}, "max_s": 59.86}
    assert reclaims[1]["first_launch_s"] == 1.01
    assert reclaims[2]["takeover_s"] == 14.999


def test_a_task_running_on_two_live_hives_fails_the_contract():
    found = _report(_clean() + _run(5_000, "hive-3", "t2", 9_000))
    assert found["windows"][0]["duplicate_claims"] == 1
    assert found["final"]["duplicate_claims"] == 1
    assert not found["contract_met"]


def test_a_reaped_leftover_ends_its_run_before_the_relaunch():
    leftover = _run(70_000, "hive-2", "t9", 0)[:2]
    leftover += [{"t": 70_500, "proc": "hive-2", "kind": "reaped", "task": "t9", "claim": CLAIM.format("t9")}]
    found = _report(_clean() + leftover + _run(71_000, "hive-2", "t9", 75_000))
    assert found["final"]["duplicate_claims"] == 0
    assert found["contract_met"], found


def test_work_lost_with_its_hive_is_an_orphan():
    records = [record for record in _clean() if not (record["proc"] == "hive-2" and record.get("task") == "t1")]
    found = _report(records)
    assert found["final"]["orphaned"] == {"t1": "lost with its hive"}
    assert found["windows"][0]["reclaim"]["max_s"] is None
    assert not found["contract_met"]


def test_an_expired_lease_with_no_holder_is_no_takeover():
    records = [record for record in _clean() if record.get("holder") != "hub-b"]
    found = _report(records)
    assert found["windows"][2]["reclaim"]["takeover_s"] is None
    assert not found["contract_met"]


def test_an_exit_the_hub_never_handled_fails_and_a_redelivered_one_does_not():
    unhandled = [record for record in _clean() if not (record["kind"] == "settled" and record["task"] == "t2")]
    assert _report(unhandled)["final"]["exit_events_never_handled"] == 1
    assert not _report(unhandled)["contract_met"]
    twice = _clean() + [{"t": 7_000, "proc": "hub-a", "kind": "settled", "task": "t2", "claim": "c-t2"}]
    assert _report(twice)["final"]["exit_events_handled_twice"] == 1
    assert _report(twice)["contract_met"]


def _restored(status: str = "verified") -> list[dict]:
    records = [_offer(0, "t1"), _offer(0, "t2"), _offer(20_000, "t3")]
    records += _run(100, "hive-1", "t1", 6_000)
    records += _run(200, "hive-2", "t2", 30_000)
    records += [{"t": 10_000, "proc": "chaos", "kind": "captured", "set_id": "s", "at": 9_500}]
    records += [{"t": 10_100, "proc": "chaos", "kind": "wiped"}]
    records += [{"t": 12_100, "proc": "chaos", "kind": "restored", "streams": 9}]
    records += [{"t": 12_150, "proc": "chaos", "kind": "verified", "status": status, "lost": {}}]
    records += [{"t": 12_200, "proc": "chaos", "kind": "reconcile-requested"}]
    records += _run(21_000, "hive-3", "t3", 27_000)
    records += [{"t": 200_000, "proc": "chaos", "kind": "reconciled"}]
    return records


def _restore_report(records: list[dict]) -> dict:
    return audit.restore_report(sorted(records, key=lambda record: record["t"]))


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_clean_restore_meets_the_contract_with_every_measure_recorded() -> None:
    found = _restore_report(_restored())
    assert found["contract_met"], found
    assert found["restore"] == {
        "status": "verified",
        "streams": 9,
        "lost_streams": {},
        "restore_error": None,
        "restore_s": 2.0,
        "capture_age_s": 2.6,
        "reconcile_s": 187.8,
    }
    assert found["final"] == {
        "offered": 3,
        "launches": 3,
        "duplicate_claims": 0,
        "reruns": 0,
        "orphans": 0,
        "orphaned": {},
        "exit_events_handled_twice": 0,
        "exit_events_never_handled": 0,
    }


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_work_launched_again_after_it_completed_is_duplicated_work() -> None:
    found = _restore_report(_restored() + _run(40_000, "hive-3", "t1", 46_000))
    assert found["final"]["duplicate_claims"] == 0
    assert found["final"]["reruns"] == 1
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_task_claimed_twice_after_the_restore_is_duplicated_work() -> None:
    found = _restore_report(_restored() + _run(15_000, "hive-3", "t2", 25_000))
    assert found["final"]["duplicate_claims"] == 1
    assert found["final"]["reruns"] == 0
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_work_offered_before_the_restore_and_never_launched_is_lost() -> None:
    records = [record for record in _restored() if not (record["proc"] == "hive-3" and record.get("task") == "t3")]
    found = _restore_report(records)
    assert found["final"]["orphaned"] == {"t3": "never launched"}
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_restore_with_no_observed_reconcile_pass_fails() -> None:
    found = _restore_report([record for record in _restored() if record["kind"] != "reconciled"])
    assert found["restore"]["reconcile_s"] is None
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_restore_the_manifest_did_not_verify_fails() -> None:
    found = _restore_report(_restored(status="partial"))
    assert found["restore"]["status"] == "partial"
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_drill_that_never_captured_or_restored_fails() -> None:
    unrestored = ("captured", "restored", "verified")
    found = _restore_report([record for record in _restored() if record["kind"] not in unrestored])
    assert found["restore"]["status"] is None
    assert found["restore"]["capture_age_s"] is None
    assert found["restore"]["restore_s"] is None
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_an_exit_the_restored_hub_never_handled_fails() -> None:
    records = [record for record in _restored() if not (record["kind"] == "settled" and record["task"] == "t3")]
    found = _restore_report(records)
    assert found["final"]["exit_events_never_handled"] == 1
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_drill_that_offered_and_launched_no_work_fails() -> None:
    work = ("offered", "launching", "launched", "exited", "settled")
    found = _restore_report([record for record in _restored() if record["kind"] not in work])
    assert found["final"]["offered"] == 0
    assert found["final"]["launches"] == 0
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_restore_that_raised_reports_its_error_and_fails() -> None:
    records = [record for record in _restored() if record["kind"] not in ("restored", "verified")]
    records += [{"t": 12_100, "proc": "chaos", "kind": "restored", "streams": 0, "error": "Shifted"}]
    records += [{"t": 12_150, "proc": "chaos", "kind": "verified", "status": "failed", "lost": {"S": ["messages"]}}]
    found = _restore_report(records)
    assert found["restore"]["restore_error"] == "Shifted"
    assert found["restore"]["lost_streams"] == {"S": ["messages"]}
    assert found["restore"]["streams"] == 0
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_restore_error_fails_even_when_the_set_verified() -> None:
    records = [record for record in _restored() if record["kind"] != "restored"]
    records += [{"t": 12_100, "proc": "chaos", "kind": "restored", "streams": 9, "error": "APIError"}]
    found = _restore_report(records)
    assert found["restore"]["status"] == "verified"
    assert found["restore"]["restore_error"] == "APIError"
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_an_offered_task_still_running_when_the_drill_ends_is_lost() -> None:
    stalled = [_offer(30_000, "t4"), *_run(31_000, "hive-1", "t4", 40_000)[:2]]
    found = _restore_report(_restored() + stalled)
    assert found["final"]["orphaned"] == {"t4": "running"}
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
@pytest.mark.parametrize("stage", ["captured", "wiped", "restored", "verified", "reconcile-requested", "reconciled"])
def test_a_drill_missing_any_restore_stage_fails(stage: str) -> None:
    found = _restore_report([record for record in _restored() if record["kind"] != stage])
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_reconcile_pass_journalled_before_the_request_fails() -> None:
    records = [record for record in _restored() if record["kind"] != "reconciled"]
    found = _restore_report(records + [{"t": 12_190, "proc": "chaos", "kind": "reconciled"}])
    assert found["restore"]["reconcile_s"] == -0.01
    assert not found["contract_met"]


@pytest.mark.feature("chaos-restore-drill-verdict")
def test_a_capture_stamped_after_its_restore_fails() -> None:
    records = [record for record in _restored() if record["kind"] != "captured"]
    found = _restore_report(records + [{"t": 10_000, "proc": "chaos", "kind": "captured", "set_id": "s", "at": 13_000}])
    assert found["restore"]["capture_age_s"] == -0.9
    assert not found["contract_met"]
