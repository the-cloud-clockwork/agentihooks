import json
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.codex_session import attach, supervisor
from scripts.codex_session.binding import CONNECTED, RECORDS, BindingStore, TransportRecord
from scripts.scheduler import pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore
from tests.store_double import StoreDouble


@pytest.fixture
def retained_viewer(monkeypatch: pytest.MonkeyPatch) -> tuple[RedisStore, dict[str, Any], TransportRecord]:
    store = RedisStore(StoreDouble())
    record = TransportRecord(
        "execution",
        1,
        "seat",
        naming.build("engineer", "a1b2c3", 1),
        "task",
        "unix:///socket",
        host_id=socket.gethostname(),
        server_pid=101,
        server_start_identity=42,
        state=CONNECTED,
    )
    bindings = BindingStore(store)
    bindings.reserve("swarm", record)
    bindings.put("swarm", record)
    bindings.add_viewer("swarm", record.execution_id, "old-pane", "terminal")
    state: dict[str, Any] = {
        "panes": [{"pane_id": "old-pane", "terminal_id": "terminal"}],
        "alive": False,
        "calls": [],
    }

    def cli(argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
        state["calls"].append(argv)
        if argv[:2] == ["pane", "list"]:
            return {"panes": state["panes"]}
        if argv[:2] == ["pane", "close"]:
            state["panes"] = []
            return {}
        return {"process_info": {"shell_pid": 1, "foreground_processes": [{"name": "bash", "pid": 1}]}}

    monkeypatch.setattr(store, "slugs", lambda: ["swarm"])
    monkeypatch.setattr(store, "agents", lambda slug: [])
    monkeypatch.setattr(pane_probe, "connect", lambda: store)
    monkeypatch.setattr(pane_probe, "call", cli)
    monkeypatch.setattr(pane_probe, "process_table", lambda: {})
    monkeypatch.setattr(pane_probe, "screen", lambda pane, environ: "last retained line")
    monkeypatch.setattr(pane_probe.herdr_panes, "load", lambda environ: [])
    monkeypatch.setattr(supervisor, "start_time", lambda pid: 42 if state["alive"] else None)
    return store, state, record


@pytest.mark.feature("dead-pane-watch-departed-inventory")
def test_departed_viewer_is_closed_after_its_original_tail_is_saved(
    retained_viewer: tuple[RedisStore, dict[str, Any], TransportRecord],
    tmp_path: Path,
) -> None:
    store, state, record = retained_viewer
    rows = pane_probe.snapshot({})
    assert len(rows) == 1 and rows[0]["owned"] and rows[0]["agent_alive"] is False
    backend = Mock()
    backend.machines.return_value = ["local"]
    backend.observe.side_effect = lambda machine: pane_probe.snapshot({})

    def close(machine: str, row: dict[str, Any], action: str) -> None:
        saved = json.loads((tmp_path / "incidents.jsonl").read_text().splitlines()[0])
        assert saved["execution"] == record.execution_id
        assert saved["last_lines"] == "last retained line" and saved["outcome"] == "pending"
        backend.notify.assert_called_once()
        pane_probe.act(row, action, {})

    backend.act.side_effect = close
    Watch(tmp_path, backend).run_pass(1000)
    assert ["pane", "close", "old-pane"] in state["calls"]
    assert Watch(tmp_path, backend).last_day(1000)[-1]["outcome"] == "success"
    assert store.agents("swarm") == []


@pytest.mark.feature("dead-pane-watch-departed-inventory")
def test_older_viewer_of_a_live_execution_uses_supported_reopen(
    retained_viewer: tuple[RedisStore, dict[str, Any], TransportRecord],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, state, record = retained_viewer
    state["alive"] = True
    agent = AgentRecord(
        record.agent_name,
        "eng",
        "task",
        pane_id="new-pane",
        execution_id=record.execution_id,
        transport=APP_SERVER_TRANSPORT,
    )
    monkeypatch.setattr(store, "agents", lambda slug: [agent])
    reopen = Mock(return_value="viewer")
    monkeypatch.setattr(attach, "local_terminal", reopen)
    rows = pane_probe.observe({}, store)
    assert len(rows) == 1 and rows[0]["pane"] == "old-pane" and rows[0]["agent_alive"] is True
    pane_probe.act(rows[0], "reopen", {})
    reopen.assert_called_once_with(store, "swarm", record.execution_id, {})
    assert not any(call[:2] == ["pane", "close"] for call in state["calls"])


@pytest.mark.feature("dead-pane-watch-departed-inventory")
@pytest.mark.parametrize("unknown", ["unrecorded", "missing-transport", "foreign-host", "reused-terminal"])
def test_unknown_viewers_are_named_without_capture_or_action(
    retained_viewer: tuple[RedisStore, dict[str, Any], TransportRecord],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    unknown: str,
) -> None:
    store, state, record = retained_viewer
    if unknown == "unrecorded":
        BindingStore(store).forget_viewers("swarm", ["old-pane"])
    elif unknown == "missing-transport":
        store.redis.hdel(store.key("swarm", RECORDS), record.execution_id)
    elif unknown == "foreign-host":
        BindingStore(store).put("swarm", replace(record, host_id="another-machine"))
    else:
        state["panes"][0]["terminal_id"] = "operator-terminal"
    capture = Mock(side_effect=AssertionError("unknown screens must not be read"))
    monkeypatch.setattr(pane_probe, "screen", capture)
    rows = pane_probe.snapshot({})
    assert len(rows) == 1 and rows[0]["pane"] == "old-pane" and rows[0]["owned"] is False
    backend = Mock()
    backend.machines.return_value = ["local"]
    backend.observe.return_value = rows
    Watch(tmp_path, backend).run_pass(1000)
    backend.act.assert_not_called()
    capture.assert_not_called()
    assert Watch(tmp_path, backend).last_day(1000)[0]["pane"] == "old-pane"


@pytest.mark.feature("dead-pane-watch-departed-inventory")
def test_departed_viewer_close_rechecks_the_current_terminal(
    retained_viewer: tuple[RedisStore, dict[str, Any], TransportRecord],
) -> None:
    store, state, _ = retained_viewer
    expected = pane_probe.observe({}, store)[0]
    state["panes"][0]["terminal_id"] = "operator-terminal"
    with pytest.raises(RuntimeError, match="ownership changed"):
        pane_probe.act(expected, "close", {})
    assert not any(call[:2] == ["pane", "close"] for call in state["calls"])


@pytest.mark.feature("dead-pane-watch-departed-inventory")
def test_registered_watch_check_catches_inventory_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import dead_pane_watch

    monkeypatch.setattr(pane_probe, "observe", lambda *args, **kwargs: [])
    assert dead_pane_watch.probe() is False


@pytest.mark.feature("dead-pane-watch-findings-grant")
def test_registered_watch_check_catches_findings_grant_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import dead_pane_watch
    from scripts.hive import auth

    granted = auth.writable_keys("watch-proof")
    monkeypatch.setattr(
        auth, "writable_keys", lambda member: tuple(key for key in granted if key != "swarm:pane-watch")
    )
    assert dead_pane_watch.probe() is False
