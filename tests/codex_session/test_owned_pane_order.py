from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.codex_session.test_dead_pane_watch import Herdr, pane, watch


class Ordered(Herdr):
    def __init__(self) -> None:
        super().__init__()
        self.rows["local"] = [pane(agent_alive=False, last_lines="bridge exited with status 23")]
        self.order: list[str] = []
        self.fail_notice = False

    def observe(self, machine: str) -> list[dict[str, Any]]:
        if machine == "local":
            self.order.append("observed")
        return super().observe(machine)

    def notify(self, slug: str, reason: str) -> None:
        saved = json.loads(self.audit.read_text().splitlines()[-1])
        assert saved["outcome"] == "pending"
        assert saved["last_lines"] == "bridge exited with status 23"
        assert saved["pane"] == "p1" and saved["terminal"] == "t1"
        assert "bridge exited with status 23" in reason
        self.order.append("saved")
        if self.fail_notice:
            raise OSError("master unavailable")
        super().notify(slug, reason)
        self.order.append("notified")

    def act(self, machine: str, row: dict[str, Any], action: str) -> None:
        assert "notified" in self.order
        super().act(machine, row, action)
        self.order.append("closed")


@pytest.mark.feature("owned-resource-provenance")
def test_original_dead_pane_evidence_is_saved_and_master_notified_before_close(tmp_path: Path) -> None:
    backend = Ordered()
    watch(tmp_path, backend).run_pass(1000)
    assert backend.order == ["observed", "saved", "notified", "closed"]
    assert backend.actions == [("local", "p1", "close")]
    assert len(backend.messages) == 1 and backend.messages[0][0] == "swarm"


@pytest.mark.feature("owned-resource-provenance")
def test_failed_master_notice_keeps_the_pane_and_retries_before_closing(tmp_path: Path) -> None:
    backend = Ordered()
    backend.fail_notice = True
    watch(tmp_path, backend).run_pass(1000)
    assert backend.actions == []
    assert "master unavailable" in backend.audit.read_text()
    backend.fail_notice = False
    watch(tmp_path, backend).run_pass(2000)
    assert backend.actions == [("local", "p1", "close")]
    assert len(backend.messages) == 1
    watch(tmp_path, backend).run_pass(3000)
    assert len(backend.messages) == 1


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize(
    "changes", [{"agent_alive": True, "viewer_alive": True}, {"agent_alive": None}, {"owned": False}]
)
def test_unowned_live_and_uncertain_panes_send_no_close_notice(tmp_path: Path, changes: dict[str, Any]) -> None:
    backend = Herdr()
    backend.rows["local"] = [pane(agent_alive=False, **changes)] if "agent_alive" not in changes else [pane(**changes)]
    watch(tmp_path, backend).run_pass(1000)
    assert backend.actions == [] and backend.messages == []


@pytest.mark.feature("owned-resource-provenance")
def test_dead_pane_notice_uses_strictly_redacted_original_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.scheduler import pane_watch

    backend = Herdr()
    backend.rows["local"] = [pane(agent_alive=False, last_lines="private evidence")]
    calls: list[str] = []

    def redact(value: str, *, mode: str) -> str:
        calls.append(mode)
        return value.replace("private evidence", "filtered evidence")

    monkeypatch.setattr(pane_watch, "redact", redact)
    watch(tmp_path, backend).run_pass(1000)
    assert len(backend.messages) == 1
    assert "filtered evidence" in backend.messages[0][1]
    assert "private evidence" not in backend.messages[0][1]
    assert calls and set(calls) == {"strict"}
