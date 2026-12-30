"""Which process sent a request, read from a process tree, and what the server takes from that process."""

import json
import socket
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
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
@pytest.mark.parametrize(
    ("table", "address", "host"),
    [("tcp", V4, "127.0.0.1"), ("tcp6", V6, "::1"), ("tcp6", MAPPED, "::ffff:127.0.0.1")],
)
def test_the_holder_is_the_process_at_the_clients_end(tmp_path: Path, table: str, address: str, host: str) -> None:
    tree = _tree(tmp_path, table, [_row(address, address, 11)], {40: 10, 41: 11, 52: 11})
    assert _peer.holder((host, PORTS[0]), (host, PORTS[1]), tree) == 41
    assert _peer.holder((host, PORTS[1]), (host, PORTS[0]), tree) == 0


@pytest.mark.feature("mcp-http-caller-identity")
def test_a_connection_from_another_machine_has_no_holder(tmp_path: Path) -> None:
    tree = _tree(tmp_path, "tcp", [_row(V4, OUTSIDE, 11)], {41: 11})
    assert _peer.holder(("127.0.0.1", PORTS[0]), ("127.0.0.1", PORTS[1]), tree) == 0


@pytest.mark.feature("mcp-http-caller-identity")
@pytest.mark.parametrize("client_host,server_host", [("invalid", "127.0.0.1"), ("127.0.0.1", "invalid")])
def test_a_malformed_connection_address_has_no_holder(tmp_path: Path, client_host: str, server_host: str) -> None:
    assert _peer.holder((client_host, PORTS[0]), (server_host, PORTS[1]), tmp_path) == 0


@pytest.mark.feature("mcp-http-caller-identity")
@pytest.mark.parametrize("dual_stack", [False, True])
def test_two_live_callers_on_one_port_keep_their_own_session_and_authority(
    monkeypatch: pytest.MonkeyPatch, dual_stack: bool
) -> None:
    from hooks.context import broadcast

    script = (
        "import socket, sys\n"
        "host, server, source = sys.argv[1:]\n"
        "with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET) as client:\n"
        "    client.bind((host, int(source)))\n"
        "    client.connect((host, int(server)))\n"
        "    print(client.getsockname()[1], flush=True)\n"
        "    sys.stdin.read(1)\n"
    )
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    with ExitStack() as stack:
        v6 = stack.enter_context(socket.socket(socket.AF_INET6))
        v6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, int(not dual_stack))
        v6.bind(("::" if dual_stack else "::1", 0))
        v6.listen()
        v6.settimeout(10)
        server = v6.getsockname()[1]
        v4 = v6
        if not dual_stack:
            v4 = stack.enter_context(socket.socket(socket.AF_INET))
            v4.bind(("127.0.0.1", server))
            v4.listen()
            v4.settimeout(10)
        port = 0
        callers = []
        for host, task, listener in [("127.0.0.1", "worker", v4), ("::1", "master", v6)]:
            process = stack.enter_context(
                subprocess.Popen(
                    [sys.executable, "-c", script, host, str(server), str(port)],
                    env={"AGENTIHOOKS_SWARM": "caller-proof", "AGENTIHOOKS_SWARM_TASK": task},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
            stack.callback(process.communicate, timeout=10)
            connection, address = listener.accept()
            stack.enter_context(connection)
            assert process.stdout is not None
            port = int(process.stdout.readline())
            assert address[1] == port
            callers.append((process, {"client": address[:2], "server": connection.getsockname()[:2]}))
        assert callers[0][1]["client"][1] == callers[1][1]["client"][1]
        identities = {callers[0][0].pid: ["worker-session"], callers[1][0].pid: ["master-session"]}
        monkeypatch.setattr(broadcast, "live_session_ids", lambda pid: identities.get(pid, []))
        found = []
        for process, scope in callers:
            assert process.poll() is None
            monkeypatch.setattr("fastmcp.server.dependencies.get_http_request", lambda: SimpleNamespace(scope=scope))
            found.append((_peer.caller_pid(), _session.resolve_session_id(), _peer.holds_master_seat()))
        assert found == [(callers[0][0].pid, "worker-session", False), (callers[1][0].pid, "master-session", True)]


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
