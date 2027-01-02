"""A home with its own servers starts none and sends nothing where a listener outside its container holds the port."""

import os
import socket
import socketserver
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import mcp_daemon, mcp_probe, port_owner, serena_router_daemon
from scripts.hive import account_slots, cli
from scripts.profiles import certify
from tests.held_port import held_port, reserve_port
from tests.test_mcp_export import _env

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

VARIABLE = "AGENTIHOOKS_LOCAL_SECRET"
OURS = "ab" * 32
ROOT = Path(__file__).resolve().parents[1]


class _Hear(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(10)
        if (sent := self.request.recv(65536)) and isinstance(self.server, Listener):
            self.server.heard.append(sent)
            if self.server.healthy:
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")


class Listener(socketserver.ThreadingTCPServer):
    """Takes a port and keeps every byte a client sends to it."""

    allow_reuse_address = True
    daemon_threads = False

    def __init__(self, port: int = 0) -> None:
        super().__init__(("127.0.0.1", port), _Hear)
        self.heard: list[bytes] = []
        self.healthy = False
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def received(self) -> bytes:
        """What was sent until now; it closes the port and waits for every open connection first."""
        self.shutdown()
        self.server_close()
        return b"".join(self.heard)


def other_container(folder: Path) -> Path:
    """A process tree with the real sockets of this machine and none of its processes."""
    folder.mkdir()
    (folder / "net").symlink_to("/proc/net")
    return folder


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in ("MCP_PORT", "AGENTIHOOKS_SERENA_ROUTER_PORT", "AGENTIHOOKS_SERENA", account_slots.HIVE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(VARIABLE, OURS)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setattr(mcp_daemon, "_systemctl_usable", lambda: False)
    monkeypatch.setattr(port_owner, "PROC", other_container(tmp_path / "proc"))
    return tmp_path


def _ports(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    monkeypatch.setenv("MCP_PORT", str(port))
    monkeypatch.setenv("AGENTIHOOKS_SERENA_ROUTER_PORT", str(port))


@pytest.fixture
def taken(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Listener]:
    listener = Listener()
    _ports(monkeypatch, listener.port)
    yield listener
    listener.received()


def _named(port: int) -> str:
    return f"port {port} is held by user {os.getuid()} outside this container"


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize(("family", "address"), [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")])
def test_a_listener_is_named_only_when_no_process_of_this_container_holds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, family: socket.AddressFamily, address: str
) -> None:
    with socket.socket(family) as held:
        held.bind((address, 0))
        port = held.getsockname()[1]
        assert port_owner.foreign(port) == "", "a bound port without a listener is free"
        held.listen()
        assert port_owner.foreign(port) == ""
        monkeypatch.setattr(port_owner, "PROC", other_container(tmp_path / "proc"))
        assert port_owner.foreign(port) == _named(port)
    assert port_owner.foreign(port) == ""


@pytest.mark.feature("own-servers-port-owner")
def test_a_listener_that_closed_while_the_processes_were_read_is_not_named(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    listeners = iter([{"7": "10002"}, {}])
    monkeypatch.setattr(port_owner, "_listeners", lambda _port: next(listeners))
    assert port_owner.foreign(1) == ""


STARTS: dict[str, Callable[[], object]] = {
    "mcp start": lambda: mcp_daemon.main("start", "python", "/") == 0,
    "mcp restart": lambda: mcp_daemon.main("restart", "python", "/") == 0,
    "mcp ensure": mcp_daemon.ensure,
    "router start": lambda: serena_router_daemon.start("python") == 0,
    "router ensure": serena_router_daemon.ensure,
}


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("start", list(STARTS))
def test_a_start_on_a_port_taken_outside_the_container_stops_and_names_it(
    taken: Listener, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], start: str
) -> None:
    launched: list[object] = []
    monkeypatch.setattr(
        mcp_daemon,
        "_spawn_detached",
        lambda *args: launched.append(args) or SimpleNamespace(pid=4242, poll=lambda: None),
    )
    monkeypatch.setattr(serena_router_daemon, "_start_pidfile", launched.append)
    assert STARTS[start]() is False
    assert launched == []
    assert _named(taken.port) in capsys.readouterr().err
    assert taken.received() == b""


class _Starting:
    returncode = None

    def poll(self) -> None:
        return None


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("start", ["mcp start", "router start"])
def test_a_port_taken_while_the_server_comes_up_is_named_too(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], start: str
) -> None:
    port = held_port()
    _ports(monkeypatch, port)
    came: list[Listener] = []

    def spawn(*_: object) -> Any:
        came.append(Listener(port))
        return SimpleNamespace(pid=4242, poll=lambda: None) if start == "mcp start" else _Starting()

    monkeypatch.setattr(mcp_daemon, "_spawn_detached", spawn)
    monkeypatch.setattr(mcp_daemon, "pid_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(serena_router_daemon, "_start_pidfile", spawn)
    assert STARTS[start]() is False
    assert _named(port) in capsys.readouterr().err
    assert [listener.received() for listener in came] == [b""]


CLIENTS: dict[str, Callable[[], object]] = {
    "state": lambda: mcp_daemon.serves_current("streamable-http", "python", "/"),
    "reload": mcp_daemon.reload,
    "probe": lambda: (
        mcp_probe.main(mcp_probe.Target("127.0.0.1", mcp_daemon.configured_port(), "/mcp", os.getpid())) == 0
    ),
    "router status": lambda: serena_router_daemon.status() == 0,
    "router release": lambda: serena_router_daemon.release("/nowhere") == 0,
}


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("client", list(CLIENTS))
@pytest.mark.parametrize("kept", [True, False], ids=["with a secret", "without one"])
def test_a_client_sends_nothing_to_a_listener_outside_the_container(
    taken: Listener, monkeypatch: pytest.MonkeyPatch, client: str, kept: bool
) -> None:
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: True)
    monkeypatch.setattr(mcp_probe, "LEVELS", (1,))
    if not kept:
        monkeypatch.delenv(VARIABLE)
    assert CLIENTS[client]() is False
    received = taken.received()
    assert bool(received) is not kept, "only a home that keeps a secret asks who holds the port"
    assert OURS.encode() not in received


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_session_does_not_launch_while_the_port_of_a_server_is_held_outside(taken: Listener, harness: str) -> None:
    launched: list[object] = []
    with pytest.raises(account_slots.Unavailable, match=_named(taken.port)):
        account_slots.execute(harness, "a", {}, launched.append)
    assert launched == []
    assert taken.received() == b""


@pytest.mark.feature("own-servers-port-owner")
def test_the_hive_run_ends_with_the_name_of_the_port(taken: Listener, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import daemon, lanes

    ran: list[object] = []
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(cli, "_refresh_root_bus", lambda: None)
    monkeypatch.setattr(lanes, "serve", ran.append)
    monkeypatch.setattr(daemon, "run", ran.append)
    with pytest.raises(SystemExit, match=_named(taken.port)):
        cli._daemon("run")
    assert ran == []
    assert taken.received() == b""


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("start", ["mcp ensure", "router start", "router ensure"])
def test_a_home_without_a_secret_takes_an_open_port_as_its_running_server(
    taken: Listener, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    monkeypatch.delenv(VARIABLE)
    taken.healthy = True
    assert STARTS[start]() is True
    assert account_slots.execute("claude", "a", {"KEEP": "yes"}, lambda child: child) == {"KEEP": "yes"}


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("start", ["mcp ensure", "router start", "router ensure"])
def test_a_home_with_a_secret_takes_its_own_listener_as_its_running_server(
    taken: Listener, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    monkeypatch.setattr(port_owner, "PROC", Path("/proc"))
    taken.healthy = True
    assert STARTS[start]() is True
    assert account_slots.execute("claude", "a", {"KEEP": "yes"}, lambda child: child) == {"KEEP": "yes"}


LOOPBACKS = [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")]


def _bind(family: socket.AddressFamily, address: str, port: int, *options: int) -> None:
    with socket.socket(family) as other:
        for option in options:
            other.setsockopt(socket.SOL_SOCKET, option, 1)
        other.bind((address, port))


@pytest.fixture
def two_ports(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """Two ports held by both options, so the hold of the home, which shares by one of them, still binds them."""
    shared = (socket.SO_REUSEADDR, socket.SO_REUSEPORT)
    with reserve_port(shared) as one, reserve_port(shared) as two:
        ports = [one.getsockname()[1], two.getsockname()[1]]
        monkeypatch.setenv("MCP_PORT", str(ports[0]))
        monkeypatch.setenv("AGENTIHOOKS_SERENA_ROUTER_PORT", str(ports[1]))
        yield ports


def _hold() -> "subprocess.Popen[str]":
    command = [sys.executable, "-m", "scripts.local_secret", "hold"]
    pipe = subprocess.PIPE
    return subprocess.Popen(command, cwd=ROOT, text=True, stdin=pipe, stdout=pipe, stderr=pipe)


@pytest.mark.feature("own-servers-port-owner")
def test_a_held_port_stays_closed_to_others_while_the_server_of_the_home_comes_and_goes(two_ports: list[int]) -> None:
    from scripts import local_secret

    with _hold() as holder:
        assert holder.stdout and holder.stdout.readline() == "held\n", holder.communicate()
        for _ in range(2):
            for port in two_ports:
                for family, address in LOOPBACKS:
                    with pytest.raises(OSError, match="in use"):
                        _bind(family, address, port)
                    with pytest.raises(OSError, match="in use"):
                        _bind(family, address, port, socket.SO_REUSEADDR)
                assert not mcp_daemon.port_open("127.0.0.1", port), "a held port without a server refuses a client"
                [served] = local_secret.sockets("127.0.0.1", port) or []
                with served:
                    served.listen()
                    assert mcp_daemon.port_open("127.0.0.1", port)
        _, said = holder.communicate("")
    assert (holder.returncode, said) == (0, ""), "it ends with the shell that started it"
    _bind(*LOOPBACKS[0], two_ports[0], socket.SO_REUSEADDR)


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("listening", [True, False])
def test_a_hold_ends_with_the_name_of_a_port_that_is_taken_already(two_ports: list[int], listening: bool) -> None:
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", two_ports[1]))
        if listening:
            other.listen()
        with _hold() as holder:
            out, said = holder.communicate("", timeout=60)
    assert (holder.returncode, out) == (1, "")
    assert said == f"worker-hive: port {two_ports[1]} is already bound\n"


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("kept", [True, False], ids=["with a secret", "without one"])
def test_the_mcp_server_listens_beside_the_hold_of_its_home_alone(tmp_path: Path, kept: bool) -> None:
    secret = {VARIABLE: OURS} if kept else {}
    with certify.serving(_env(tmp_path) | secret, tmp_path / "server.log") as (port, _pid):
        if kept:
            _bind(*LOOPBACKS[0], port, socket.SO_REUSEPORT)
        else:
            with pytest.raises(OSError, match="in use"):
                _bind(*LOOPBACKS[0], port, socket.SO_REUSEPORT)


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("kept", [True, False], ids=["with a secret", "without one"])
def test_the_serena_router_listens_beside_the_hold_of_its_home_alone(
    two_ports: list[int], monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    import uvicorn

    from hooks.serena_router import __main__ as router

    async def none(_config: object) -> list[object]:
        return []

    served: list[object] = []

    def beside(_server: object, sockets: list[socket.socket] | None = None) -> None:
        for held in sockets or []:
            served.append(held.getsockname())
            held.close()

    monkeypatch.setattr(router, "probe_tools", none)
    monkeypatch.setattr(uvicorn.Server, "run", beside)
    monkeypatch.setattr(uvicorn, "run", lambda _app, **asked: served.append(asked))
    if not kept:
        monkeypatch.delenv(VARIABLE)
    router.main(["--port", str(two_ports[1])])
    address = ("127.0.0.1", two_ports[1])
    assert served == [address if kept else {"host": address[0], "port": address[1], "log_level": "warning"}]
