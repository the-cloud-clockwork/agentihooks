import json
from pathlib import Path
from typing import Any

import pytest

from scripts.codex_session import attach
from scripts.codex_session.binding import CONNECTED, TransportRecord


def transport() -> TransportRecord:
    return TransportRecord(
        "execution", 1, "seat", "agent", "task", "unix:///socket", thread_id="thread", state=CONNECTED
    )


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.feature("dead-pane-watch")
def test_attach_waits_for_persisted_session_beyond_early_exit_window() -> None:
    clock = Clock()
    started = []
    result = attach.attach(
        transport,
        lambda argv: started.append(clock()) or 0,
        "codex",
        15,
        clock,
        clock.sleep,
        ready=lambda record: clock() >= 8,
    )
    assert result == 0
    assert started == [8.0]


@pytest.mark.feature("dead-pane-watch")
def test_unpersisted_session_has_one_bounded_deadline() -> None:
    clock = Clock()
    with pytest.raises(attach.AttachError):
        attach.attach(
            transport, lambda argv: pytest.fail("viewer started"), "codex", 7, clock, clock.sleep, ready=lambda r: False
        )
    assert clock() == 7


@pytest.mark.feature("dead-pane-watch")
def test_clean_viewer_closure_is_not_retried_after_readiness() -> None:
    clock = Clock()
    calls = []

    def run(argv: list[str]) -> int:
        calls.append(argv)
        clock.sleep(12)
        return 0

    assert attach.attach(transport, run, "codex", 20, clock, clock.sleep, ready=lambda r: True) == 0
    assert len(calls) == 1


def pane(**changes: Any) -> dict[str, Any]:
    return {
        "slug": "swarm",
        "agent": "engineer",
        "execution": "execution",
        "pane": "p1",
        "terminal": "t1",
        "owned": True,
        "present": True,
        "agent_alive": True,
        "viewer_alive": False,
        "last_lines": "Failed to resume session",
        **changes,
    }


class Herdr:
    def __init__(self) -> None:
        self.rows = {"local": [pane()], "remote": []}
        self.actions: list[tuple[str, str, str]] = []
        self.messages: list[tuple[str, str]] = []
        self.failed: set[str] = set()
        self.addresses: dict[str, str] | None = None
        self.audit: Path

    def machines(self) -> list[str]:
        return list(self.rows)

    def observe(self, machine: str) -> list[dict[str, Any]]:
        if machine in self.failed:
            raise OSError("machine did not answer")
        return self.rows[machine]

    def act(self, machine: str, row: dict[str, Any], action: str) -> None:
        saved = self.audit.read_text()
        assert row["agent"] in saved and "pending" in saved
        self.actions.append((machine, row["pane"], action))

    def notify(self, slug: str, reason: str) -> None:
        self.messages.append((slug, reason))

    def current_targets(self, machine: str) -> dict[str, str] | None:
        return self.addresses

    def refresh(self, targets: dict[str, str]) -> None:
        self.actions.extend((machine, target, "refresh") for machine, target in targets.items())

    def slugs(self) -> list[str]:
        return ["swarm"]


def watch(root: Path, herdr: Herdr) -> Any:
    from scripts.scheduler.pane_watch import Watch

    herdr.audit = root / "incidents.jsonl"
    return Watch(root, herdr)


@pytest.mark.feature("dead-pane-watch")
def test_missing_viewer_is_saved_before_supported_reopen(tmp_path: Path) -> None:
    herdr = Herdr()
    watch(tmp_path, herdr).run_pass(1000)
    assert herdr.actions == [("local", "p1", "reopen")]
    rows = [json.loads(line) for line in herdr.audit.read_text().splitlines()]
    assert {key: rows[-1][key] for key in ("agent", "pane", "machine", "at")} == {
        "agent": "engineer",
        "pane": "p1",
        "machine": "local",
        "at": 1000,
    }
    assert rows[-1]["action"] == "reopen"
    assert rows[-1]["reason"] == "viewer missing while agent process is alive"
    assert rows[-1]["last_lines"] == "Failed to resume session"
    assert rows[-1]["outcome"] == "success"


@pytest.mark.feature("dead-pane-watch")
def test_live_viewer_ignores_failure_text(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.rows["local"] = [pane(viewer_alive=True)]
    watch(tmp_path, herdr).run_pass(1000)
    assert herdr.actions == []


@pytest.mark.feature("dead-pane-watch")
@pytest.mark.parametrize(
    "changes",
    [
        {"present": False},
        {"owned": False},
        {"terminal": ""},
        {"slug": ""},
        {"agent_alive": None},
        {"viewer_alive": None},
    ],
)
def test_closed_unowned_and_unknown_panes_are_never_touched(tmp_path: Path, changes: dict[str, Any]) -> None:
    herdr = Herdr()
    herdr.rows["local"] = [pane(**changes)]
    watch(tmp_path, herdr).run_pass(1000)
    assert herdr.actions == []


@pytest.mark.feature("dead-pane-watch")
def test_ended_agent_reason_is_kept_before_pane_close(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.rows["local"] = [pane(agent_alive=False)]
    watch(tmp_path, herdr).run_pass(1000)
    assert herdr.actions == [("local", "p1", "close")]
    assert "agent process ended" in herdr.audit.read_text()


@pytest.mark.feature("dead-pane-watch")
def test_retry_budget_and_single_notice_survive_new_watch_instances(tmp_path: Path) -> None:
    herdr = Herdr()
    for now in (1000, 1120, 1240, 1360, 1480):
        watch(tmp_path, herdr).run_pass(now)
    assert len(herdr.actions) == 3
    assert len(herdr.messages) == 1
    watch(tmp_path, herdr).run_pass(4601)
    assert len(herdr.actions) == 4


@pytest.mark.feature("dead-pane-watch")
def test_catalog_replacement_cannot_reset_an_agents_hourly_budget(tmp_path: Path) -> None:
    herdr = Herdr()
    for now in (1000, 1120, 1240):
        watch(tmp_path, herdr).run_pass(now)
    herdr.rows["replacement-machine"] = herdr.rows.pop("local")
    watch(tmp_path, herdr).run_pass(1360)
    assert len(herdr.actions) == 3
    assert len(herdr.messages) == 1


@pytest.mark.feature("dead-pane-watch")
def test_unreachable_machine_is_recorded_without_mutation_and_other_machine_recovers(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.failed.add("remote")
    watch(tmp_path, herdr).run_pass(1000)
    assert herdr.actions == [("local", "p1", "reopen")]
    assert "machine did not answer" in herdr.audit.read_text()


@pytest.mark.feature("dead-pane-watch")
def test_stale_live_hive_refreshes_each_authoritative_pod_after_five_minutes(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.rows["local"] = []
    herdr.failed.add("remote")
    herdr.addresses = {"pod-one": "ssh://worker@new:2201", "pod-two": "ssh://worker@new:2202"}
    watch(tmp_path, herdr).run_pass(1000)
    watch(tmp_path, herdr).run_pass(1299)
    assert herdr.actions == []
    watch(tmp_path, herdr).run_pass(1300)
    assert herdr.actions == [
        ("pod-one", "ssh://worker@new:2201", "refresh"),
        ("pod-two", "ssh://worker@new:2202", "refresh"),
    ]


@pytest.mark.feature("dead-pane-watch")
def test_missing_hive_address_notifies_once_and_changes_nothing(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.rows["local"] = []
    herdr.failed.add("remote")
    for now in (1000, 1300, 1420):
        watch(tmp_path, herdr).run_pass(now)
    assert herdr.actions == []
    assert len(herdr.messages) == 1


@pytest.mark.feature("dead-pane-watch")
def test_last_day_evidence_and_grouped_findings(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.rows["local"].append(pane(agent="engineer-two", execution="two", pane="p2", terminal="t2"))
    running = watch(tmp_path, herdr)
    running.run_pass(1000)
    rows = running.last_day(1000 + 86400)
    assert len([r for r in rows if r["outcome"] == "success"]) == 2
    assert running.last_day(1001 + 86400) == []
    findings = running.findings(1000)
    assert len(findings) == 1
    assert findings[0].kind == "dead-pane-viewer"
    assert findings[0].measure == 2


@pytest.mark.feature("dead-pane-watch")
def test_watch_is_registered_on_operator_scheduler_every_two_minutes() -> None:
    from scripts.swarm_v2.herdr.operator_setup import JOBS

    assert any(name == "watch" and every == 120 for name, callback, every in JOBS)
