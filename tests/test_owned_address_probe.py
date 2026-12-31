from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from hooks.mcp import _peer
from scripts import owned_exec, owned_launches
from scripts.feature_checks import mcp_caller_by_address as proof

pytestmark = pytest.mark.unit


def clients_stub(monkeypatch: pytest.MonkeyPatch) -> list[MagicMock]:
    listener = MagicMock()
    listener.__enter__.return_value = listener
    listener.getsockname.return_value = ("::", 40000, 0, 0)
    clients = []
    accepted = []
    for index, host in enumerate(("127.0.0.1", "::1")):
        client = MagicMock(pid=99999990 + index)
        client.__enter__.return_value = client
        client.poll.return_value = None
        client.stdout.readline.return_value = "40001\n"
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getpeername.return_value = (host, 40001)
        connection.getsockname.return_value = (host, 40000)
        clients.append(client)
        accepted.append((connection, (host, 40001)))
    listener.accept.side_effect = accepted
    monkeypatch.setattr(proof.socket, "socket", Mock(return_value=listener))
    monkeypatch.setattr(proof.subprocess, "Popen", Mock(side_effect=clients))
    pids = {host: child.pid for host, child in zip(("127.0.0.1", "::1"), clients)}
    monkeypatch.setattr(_peer, "holder", lambda client, server: pids[client[0]])
    return clients


@pytest.mark.feature("owned-resource-provenance")
def test_address_probe_reserves_each_waiting_client_before_spawn_and_preserves_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    clients = clients_stub(monkeypatch)
    spawned = []

    def spawn(argv: Sequence[str], **kwargs: Any) -> MagicMock:
        index = len(spawned)
        records = owned_launches.read_records(registry)
        assert len(records) == index + 1
        record = next(row for row in records if row["id"] == kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"])
        assert record["kind"] == "bounded-child" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert tuple(argv[:5]) == (sys.executable, "-m", "scripts.owned_exec", "--no-stdio", "--")
        assert tuple(argv[5:7]) == (sys.executable, "-c")
        host, port = ("127.0.0.1", "0") if index == 0 else ("::1", "40001")
        assert tuple(argv[-3:]) == (host, "40000", port)
        assert set(kwargs) == {"env", "stdin", "stdout", "stderr", "text"}
        assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(registry)
        assert owned_exec.target_environment(kwargs["env"]) == {"PATH": os.defpath}
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["stdout"] == subprocess.PIPE and kwargs["text"] is True
        spawned.append(record["id"])
        return clients[index]

    monkeypatch.setattr(proof.subprocess, "Popen", spawn)
    assert proof.read() is True
    assert len(set(spawned)) == 2
    for child in clients:
        child.kill.assert_called_once()
        child.__exit__.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error", [OSError, ValueError])
def test_address_probe_ticket_failure_starts_no_client_and_keeps_its_false_result(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    clients_stub(monkeypatch)
    spawn = proof.subprocess.Popen
    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error("registry unavailable")))
    assert proof.read() is False
    assert isinstance(spawn, Mock)
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error", [OSError, ValueError])
def test_second_address_client_ticket_failure_still_drains_the_first(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    clients = clients_stub(monkeypatch)
    spawn = proof.subprocess.Popen
    prepare = owned_launches.prepare_process
    attempts = 0

    def fail_second(*args: Any, **kwargs: Any) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise error("registry unavailable")
        return prepare(*args, **kwargs)

    monkeypatch.setattr(owned_launches, "prepare_process", fail_second)
    assert proof.read() is False
    assert isinstance(spawn, Mock) and spawn.call_count == 1
    clients[0].kill.assert_called_once()
    clients[0].__exit__.assert_called_once()
    clients[1].__enter__.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_real_address_clients_claim_before_socket_inspection_and_keep_raw_client_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    resolve = _peer.holder
    observed = []

    def inspect_client(client: _peer.Endpoint, server: _peer.Endpoint) -> int | None:
        pid = resolve(client, server)
        records = owned_launches.read_records(registry)
        assert len(records) == 2
        [record] = [row for row in records if row["identity"] and row["identity"]["pid"] == pid]
        assert record["kind"] == "bounded-child" and record["phase"] == "running"
        assert record["identity"] == owned_launches.identity(pid, Path("/proc"))
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert "client_mode" not in record and "stdio" not in record
        observed.append(record)
        return pid

    monkeypatch.setattr(_peer, "holder", inspect_client)
    assert proof.read() is True
    assert len(observed) == 2 and observed[0]["id"] != observed[1]["id"]
    for record in observed:
        assert owned_launches.identity(record["identity"]["pid"], Path("/proc")) != record["identity"]
