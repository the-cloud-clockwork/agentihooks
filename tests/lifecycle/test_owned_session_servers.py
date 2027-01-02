from __future__ import annotations

import os
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import owned, owned_unix
from scripts.feature_checks import owned_session_servers
from scripts.owned_launches import read_records
from scripts.swarm import fresh_proof
from tests.lifecycle.test_owned import SERVING_KINDS, end_owner, machine, process, register, snapshot, switch_on
from tests.lifecycle.test_owned_services import row

__all__ = ["machine"]

CHECK = "owned-server-without-report-ended"
FREE = "owner gone, confirmation grace remains"
LISTENS = "0: 00000002 00000000 00010000 0001 01 77 /run/s"
VIEWER = "0: 00000003 00000000 00000000 0001 03 78 /run/s"
WAITING = "0: 00000002 00000000 00000000 0001 02 0 /run/s"
UNNAMED = "0: 00000003 00000000 00000000 0001 03 78"


def below(proc: Path, parent: int, pid: int, command: str) -> None:
    process(proc, pid, 1000 + pid, command)
    (proc / f"{parent}/task/{parent}/children").write_text(f"{pid} ")


def holds(proc: Path, pid: int, *links: str) -> None:
    for number, link in enumerate(links, start=3):
        (proc / f"{pid}/fd/{number}").symlink_to(link)


@pytest.mark.feature("owned-server-without-report-ended")
@pytest.mark.parametrize("kind", SERVING_KINDS)
def test_an_ownerless_server_without_a_report_is_ended_and_one_with_a_client_is_kept(kind: str) -> None:
    assert owned_session_servers.probe((kind,))


@pytest.mark.feature("owned-server-without-report-ended")
@pytest.mark.parametrize(
    ("links", "unix", "tcp", "expected"),
    [
        pytest.param((), None, [], False, id="nothing open"),
        pytest.param(("socket:[77]",), [LISTENS], [], False, id="a listener alone"),
        pytest.param(("socket:[77]", "socket:[78]"), [LISTENS, VIEWER], [], True, id="a viewer on its socket"),
        pytest.param(("socket:[77]",), [LISTENS, WAITING], [], True, id="a viewer not yet let in"),
        pytest.param(("socket:[77]", "socket:[78]"), [LISTENS, UNNAMED], [], None, id="an unknown socket"),
        pytest.param(("socket:[77]",), None, [], None, id="sockets that cannot be read"),
        pytest.param(("socket:[77]", "socket:[79]"), [LISTENS], [row(50000, "01", 79)], True, id="a call outside"),
        pytest.param(("socket:[79]",), [], [row(8642, "0A", 79)], False, id="a port nobody uses"),
        pytest.param(
            ("socket:[77]", "socket:[79]"),
            [LISTENS],
            [row(8642, "0A", 79)],
            False,
            id="a port and a socket nobody uses",
        ),
        pytest.param(("socket:[79]",), [], [row(8642, "0A", 79), row(8642, "01", 0)], True, id="a call not yet let in"),
        pytest.param(
            ("socket:[79]",), [], [row(8642, "0A", 79), row(8642, "08", 0)], False, id="a caller that left unheard"
        ),
        pytest.param(("pipe:[90]",), None, [], False, id="a pipe of its own"),
        pytest.param(("pipe:[91]",), None, [], True, id="a pipe held outside"),
        pytest.param(("pipe:[92]",), None, [], False, id="a pipe to its code mode helper"),
    ],
)
def test_what_the_kernel_shows_of_a_server_without_a_report(
    machine: tuple[Path, Path],
    links: tuple[str, ...],
    unix: list[str] | None,
    tcp: list[str],
    expected: bool | None,
) -> None:
    proc, home = machine
    register(machine, "codex-app-server")
    holds(proc, 101, *links)
    holds(proc, 102, "pipe:[91]")
    below(proc, 101, 103, "codex-code-mode")
    holds(proc, 103, "pipe:[92]")
    (proc / "101/net").mkdir()
    (proc / "101/net/tcp").write_text("\n".join(["header", *tcp]) + "\n")
    (proc / "101/net/tcp6").write_text("header\n")
    if unix is not None:
        (proc / "101/net/unix").write_text("\n".join(["header", *unix]) + "\n")
    (record,) = read_records(home)
    assert owned.clients(record, snapshot(proc), home, proc) is expected
    below(proc, 103, 104, "bash")
    assert owned.clients(record, snapshot(proc), home, proc) is True


@pytest.mark.feature("owned-server-without-report-ended")
@pytest.mark.parametrize("kind", SERVING_KINDS)
def test_an_agent_below_the_server_during_the_grace_starts_it_again(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    switch_on(monkeypatch, kind)
    register(machine, kind)
    end_owner(proc)

    def reason(at: float) -> str:
        return owned.sweep_owned(snapshot(proc, at), home, act=True, proc=proc)["records"][0]["reason"]

    assert reason(100) == FREE
    below(proc, 101, 103, "claude")
    assert reason(1000) in {"live agent or uncertain descendant in resource tree", "client connected"}
    (proc / "101/task/101/children").write_text("")
    assert reason(2000) == FREE


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("owned-server-without-report-ended")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("hung-search-server-ended")
def test_a_search_server_that_hangs_after_its_router_is_gone_is_ended_by_force(tmp_path: Path) -> None:
    try:
        assert owned_session_servers.hung_ended(tmp_path)
    finally:
        owned_session_servers.drained(tmp_path)


@pytest.mark.feature("owned-server-without-report-ended")
@pytest.mark.parametrize("answer", [None, False])
def test_the_check_fails_when_the_sweep_misjudges_the_clients(
    monkeypatch: pytest.MonkeyPatch, answer: bool | None
) -> None:
    monkeypatch.setattr(owned, "clients", lambda *_: answer)
    assert not owned_session_servers.probe()


@pytest.mark.feature("owned-server-without-report-ended")
def test_a_failed_first_look_names_the_kind_and_observed_reasons(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    assert not owned_session_servers.probe(("tool-server",))
    evidence = capsys.readouterr().err
    assert "tool-server first sweep" in evidence
    assert "owner gone, confirmation grace remains" in evidence


def long_folder(folder: Path) -> Path:
    below = folder / ("d" * 120)
    below.mkdir()
    return below


@pytest.mark.feature("owned-server-without-report-ended")
def test_a_server_below_a_folder_longer_than_a_socket_path_is_judged_too(tmp_path: Path) -> None:
    root = long_folder(tmp_path)
    try:
        assert owned_session_servers.ended(root, "codex-app-server")
    finally:
        owned_session_servers.drained(root)


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("hung-search-server-ended")
def test_a_younger_neighbour_that_hides_its_descriptors_does_not_answer_for_the_hung_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    neighbours: list[subprocess.Popen[bytes]] = []
    links, sweep = owned_unix.descriptor_links, owned_session_servers.swept

    def hidden(folder: Path) -> set[str]:
        if folder.parent.name in {str(neighbour.pid) for neighbour in neighbours}:
            raise PermissionError("another user namespace")
        return links(folder)

    def swept(root: Path, later: float) -> dict[int, dict[str, Any]]:
        if not neighbours:
            neighbours.append(subprocess.Popen(["sleep", "60"]))
        return sweep(root, later)

    monkeypatch.setattr(owned_unix, "descriptor_links", hidden)
    monkeypatch.setattr(owned_session_servers, "swept", swept)
    root = long_folder(tmp_path)
    try:
        assert owned_session_servers.hung_ended(root)
    finally:
        owned_session_servers.drained(root)
        for neighbour in neighbours:
            neighbour.kill()
            neighbour.wait(timeout=10)


@pytest.mark.feature("owned-server-without-report-ended")
@pytest.mark.parametrize("kind", ["tool-server", "codex-app-server"])
def test_the_check_consumes_the_server_acceptance_before_using_the_connection(tmp_path: Path, kind: str) -> None:
    root = long_folder(tmp_path)
    name = f"{kind}-busy"
    if kind in owned_session_servers.UNIX_KINDS:
        listener = socket.socket(socket.AF_UNIX)
        folder = os.open(root, os.O_DIRECTORY)
        listener.bind(f"/proc/self/fd/{folder}/{name}.sock")
        os.close(folder)
        listener.listen()
    else:
        listener = socket.create_server(("127.0.0.1", 0))
        (root / f"{name}.port").write_text(str(listener.getsockname()[1]))
    listener.settimeout(10)

    def serve() -> None:
        with listener.accept()[0] as peer:
            peer.settimeout(10)
            peer.sendall(b"\x00")
            assert peer.recv(1) == b"?"
            peer.sendall(b"!")

    with listener, ThreadPoolExecutor(max_workers=1) as pool:
        serving = pool.submit(serve)
        with owned_session_servers.connected(root, name, kind) as client:
            client.settimeout(10)
            client.sendall(b"?")
            response = client.recv(1)
            serving.result(timeout=10)
    assert response == b"!", "the acceptance acknowledgement must be consumed before the connection is used"
