"""Every place that opens the swarm's records is known, so none reads the swarm's keys past the gate that opens them."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLIENTS = {
    "scripts/ci_lab/lab_records.py": "the lab's keys, which are in a bucket of their own",
    "scripts/feature_checks/agent_list_changes.py": "records held in memory for a live check",
    "scripts/feature_checks/codex_idle_look.py": "records held in memory for a live check",
    "scripts/feature_checks/cut_runs_counted.py": "records held in memory for a live check",
    "scripts/feature_checks/ended_agent_sender.py": "records held in memory for a live check",
    "scripts/feature_checks/exits_moved_message.py": "records held in memory for a live check",
    "scripts/feature_checks/forked_process_bus.py": "a stand in connection for a live check, which asks no server",
    "scripts/feature_checks/held_draft_wake.py": "records held in memory for a live check",
    "scripts/feature_checks/inbox_idle_look.py": "records held in memory for a live check",
    "scripts/feature_checks/own_checks_wait.py": "records held in memory for a live check",
    "scripts/feature_checks/pane_watch_machines_stand_together.py": "records held in memory for a live check",
    "scripts/feature_checks/quiet_steady_work.py": "records held in memory for a live check",
    "scripts/feature_checks/refused_login_seats.py": "records held in memory for a live check",
    "scripts/feature_checks/scheduler_dead_history.py": "records held in memory for a live check",
    "scripts/feature_checks/seat_status_changes_nothing.py": "records held in memory for a live check",
    "scripts/feature_checks/successor_remote_slot.py": "records held in memory for a live check",
    "scripts/feature_checks/swarm_remove_own_records.py": "records held in memory for the removal check",
    "scripts/feature_checks/swarm_without_redis.py": "the live check that the keys are read from NATS",
    "scripts/feature_checks/tick_report_asked_passes.py": "records held in memory for a live check",
    "scripts/hive/daemon.py": "a hive's two clients, opened the way its source opens",
    "scripts/inbox/hook_records.py": "a hook's client",
    "scripts/inbox/inspection.py": "a read only seat diagnostic over a separate nonprovisioning connection",
    "scripts/swarm/fresh_proof.py": "records held in memory for a proof",
    "scripts/swarm/store.py": "the client of every other process",
}
RECORDS = {
    "scripts/ci_lab/lab_records.py": "the lab's bucket",
    "scripts/feature_checks/forked_process_bus.py": "a stand in connection for a live check, which asks no server",
    "scripts/inbox/hook_records.py": "what a hook's client stands on",
    "scripts/inbox/inspection.py": "seat and scheduler metadata read without provisioning records or opening their gate",
    "scripts/inbox/record_client.py": "what every other client stands on",
    "scripts/inbox/record_store.py": "the bucket of logins beside the records themselves",
    "scripts/inbox/record_sweep.py": "the sweep of ended keys in the lab's bucket",
}


def calls(path: Path, name: str) -> bool:
    return any(
        isinstance(node, ast.Call) and name in (getattr(node.func, "id", ""), getattr(node.func, "attr", ""))
        for node in ast.walk(ast.parse(path.read_text()))
    )


@pytest.mark.feature("redis-clients-follow-the-gate")
@pytest.mark.parametrize(("name", "known"), [("StoreClient", CLIENTS), ("Answering", RECORDS)])
def test_only_known_places_open_the_records(name: str, known: dict[str, str]) -> None:
    found = {
        str(path.relative_to(ROOT))
        for folder in ("hooks", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if name in path.read_text() and calls(path, name)
    }
    assert found == {*known}
