"""Which process sent a request, read from a process tree, and what the server takes from that process."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _peer, _session, agents, plans, sessions

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

HEAD = "  sl  local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode"
PORTS = (0xC001, 0x21C2)
V4, V6, MAPPED, OUTSIDE = "0100007F", "0" * 24 + "01000000", "0" * 16 + "FFFF00000100007F", "0A00000A"


def _row(local: str, remote: str, inode: int) -> str:
    return f"0: {local}:{PORTS[0]:04X} {remote}:{PORTS[1]:04X} 01 0:0 00:0 0 1000 0 {inode} 1"


def _tree(root: Path, table: str, rows: list[str], holders: dict[int, int]) -> Path:
    (root / "net").mkdir()
    (root / "net" / table).write_text("\n".join([HEAD, *rows]) + "\n")
    for pid, inode in holders.items():
        (root / str(pid) / "fd").mkdir(parents=True)
        (root / str(pid) / "fd" / "7").symlink_to(f"socket:[{inode}]")
    return root


@pytest.mark.feature("mcp-http-caller-identity")
@pytest.mark.parametrize(("table", "address"), [("tcp", V4), ("tcp6", V6), ("tcp6", MAPPED)])
def test_the_holder_is_the_process_at_the_clients_end(tmp_path: Path, table: str, address: str) -> None:
    tree = _tree(tmp_path, table, [_row(address, address, 11)], {40: 10, 41: 11, 52: 11})
    assert _peer.holder(*PORTS, tree) == 41
    assert _peer.holder(PORTS[1], PORTS[0], tree) == 0


@pytest.mark.feature("mcp-http-caller-identity")
def test_a_connection_from_another_machine_has_no_holder(tmp_path: Path) -> None:
    assert _peer.holder(*PORTS, _tree(tmp_path, "tcp", [_row(V4, OUTSIDE, 11)], {41: 11})) == 0


@pytest.mark.feature("mcp-http-caller-identity")
def test_only_the_named_variables_of_a_process_are_read(tmp_path: Path) -> None:
    (tmp_path / "41").mkdir()
    (tmp_path / "41" / "environ").write_bytes(b"HOME=/h=1\0OTHER=x\0")
    assert _peer.environment(41, ("HOME", "PWD"), tmp_path) == {"HOME": "/h=1"}
    assert _peer.environment(42, ("HOME",), tmp_path) == {}


@pytest.fixture
def calling(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A shared server asked by a process that was started with these variables and sends no header."""
    launched: dict[str, str] = {}

    def environment(pid: int, names: tuple[str, ...]) -> dict[str, str]:
        return {name: launched[name] for name in names if name in launched}

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(_peer, "caller_pid", lambda: 41)
    monkeypatch.setattr(_peer, "environment", environment)
    return launched


@pytest.mark.feature("mcp-http-caller-identity")
def test_a_worker_run_that_sends_no_header_still_cannot_nest_a_run(calling: dict[str, str]) -> None:
    calling["AGENTIHOOKS_WORKER_RUN"] = "1"
    assert json.loads(agents.agent_run("engineer", "Nest a run")) == {"success": False, "error": agents.NESTED}


@pytest.mark.feature("mcp-http-caller-identity")
def test_a_session_keeps_its_own_narrower_grant(calling: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(sessions.PRINCIPAL_ENV, "operator")
    monkeypatch.setenv(sessions.PROJECTS_ENV, "one,two")
    assert sessions.grant().projects == {"one", "two"}
    calling[sessions.PROJECTS_ENV] = "one"
    assert sessions.grant().projects == {"one"}


@pytest.mark.feature("mcp-http-caller-identity")
def test_a_plan_is_ingested_by_a_process_that_carries_the_callers_identity(
    calling: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calling[_session.LEDGER_TOKEN] = "caller"
    monkeypatch.setenv(_session.LEDGER_TOKEN, "server")
    headers = {"x-agentihooks-agent-name": "engineer@1", "x-agentihooks-pwd": str(tmp_path)}
    monkeypatch.setattr("fastmcp.server.dependencies.get_http_headers", lambda: headers)
    ran: list[dict[str, Any]] = []

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        ran.append({"command": command, **options})
        code = 0 if len(ran) == 1 else 1
        return subprocess.CompletedProcess(command, code, 'chatter\n{"plan": "p", "phases": []}\n', "refused\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert plans.run("plan.md", "", "demo", True) == {
        "success": True,
        "plan": "p",
        "phases": [],
        "state": "dry run",
    }
    assert ran[0]["command"][-5:] == ["ingest", str(tmp_path / "plan.md"), "--ledger", "demo", "--dry-run"]
    assert ran[0]["cwd"] == str(tmp_path)
    assert ran[0]["env"]["AGENTIHOOKS_AGENT_NAME"] == "engineer@1"
    assert ran[0]["env"][_session.LEDGER_TOKEN] == "caller"
    assert plans.run("plan.md", "", "demo", False) == {"success": False, "error": "refused"}
