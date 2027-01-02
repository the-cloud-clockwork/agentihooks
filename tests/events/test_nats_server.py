import asyncio
import json
import socket
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import nats as nats_py
import pytest
from nats.js.api import StreamConfig

from tests.events import nats_server
from tests.held_port import reserve_port


def test_a_listening_port_does_not_make_an_unstarted_child_ready(monkeypatch, tmp_path):
    process = SimpleNamespace(
        pid=123,
        returncode=1,
        poll=Mock(side_effect=[None, 1]),
        terminate=Mock(),
        wait=Mock(),
    )
    listener = Mock()
    monkeypatch.setattr(nats_server, "binary", lambda: "nats-server")
    monkeypatch.setattr(nats_server.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(nats_server.socket, "create_connection", listener)

    with pytest.raises(RuntimeError, match="nats-server exited with 1"):
        with nats_server.running(tmp_path / "jetstream"):
            pytest.fail("the fixture accepted another process's listener")

    listener.assert_not_called()
    process.terminate.assert_called_once_with()
    process.wait.assert_called_once_with(10)


def test_a_fixture_uses_only_its_childs_published_listener(monkeypatch, tmp_path):
    process = SimpleNamespace(pid=123, poll=Mock(return_value=None), terminate=Mock(), wait=Mock())
    launched = []

    def launch(command, **kwargs):
        launched.append(command)
        ports = Path(command[command.index("--ports_file_dir") + 1])
        (ports / "nats-server_456.ports").write_text(json.dumps({"nats": ["nats://127.0.0.1:4222"]}))
        (ports / "nats-server_123.ports").write_text(json.dumps({"nats": ["nats://127.0.0.1:5123"]}))
        return process

    monkeypatch.setattr(nats_server, "binary", lambda: "/bin/nats-server")
    monkeypatch.setattr(nats_server.subprocess, "Popen", launch)
    with nats_server.running(tmp_path / "jetstream") as url:
        assert url == "nats://127.0.0.1:5123"
        process.terminate.assert_not_called()

    assert launched[0][launched[0].index("-p") + 1] == "-1"
    process.terminate.assert_called_once_with()
    process.wait.assert_called_once_with(10)


def test_a_partial_ports_file_waits_for_the_childs_complete_publication(monkeypatch, tmp_path):
    ports = tmp_path / "nats-server_123.ports"
    ports.write_text('{"nats":')
    process = SimpleNamespace(poll=Mock(return_value=None))
    pause = Mock(side_effect=lambda _: ports.write_text(json.dumps({"nats": ["nats://127.0.0.1:5123"]})))
    monkeypatch.setattr(nats_server.time, "sleep", pause)

    assert nats_server._wait_url(ports, process) == "nats://127.0.0.1:5123"
    pause.assert_called_once_with(0.02)


@pytest.mark.feature("ci-nats-test-server-start")
def test_a_server_that_exits_while_starting_shows_the_end_of_its_log(tmp_path: Path) -> None:
    ports = list[int]()

    def command(port: int) -> list[str]:
        ports.append(port)
        return ["sh", "-c", "seq 30; echo the setting is unknown >&2; exit 3"]

    with pytest.raises(RuntimeError) as failed:
        with nats_server.on_free_port(command, tmp_path / "nats.log"):
            pytest.fail("a server that ended counts as started")
    assert str(failed.value).splitlines() == [
        "nats-server exited with 3",
        "the last lines of its log:",
        *map(str, range(12, 31)),
        "the setting is unknown",
    ]
    assert len(ports) == 1

    (tmp_path / "jetstream").write_text("not a folder")
    with pytest.raises(RuntimeError) as failed:
        with nats_server.running(tmp_path / "jetstream", on_disk=True):
            pytest.fail("a server without a store counts as started")
    first, second, *_, last = str(failed.value).splitlines()
    assert (first, second) == ("nats-server exited with 1", "the last lines of its log:")
    assert "[FTL]" in last


@pytest.mark.feature("ci-nats-test-server-start")
def test_a_port_that_was_taken_is_changed_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def command(port: int) -> list[str]:
        return [nats_server.binary(), "-a", "127.0.0.1", "-p", str(port)]

    free, first, second, third = (reserve_port() for _ in range(4))
    chosen = free.getsockname()[1]
    with ExitStack() as listeners:
        for taken in (first, second, third):
            listeners.enter_context(socket.create_server(taken.getsockname()))
        monkeypatch.setattr(nats_server, "reserve_port", Mock(side_effect=[first, free]))
        with nats_server.on_free_port(command, tmp_path / "nats.log") as port:
            assert port == chosen
        monkeypatch.setattr(nats_server, "reserve_port", Mock(side_effect=[second, third]))
        with pytest.raises(RuntimeError, match=nats_server.PORT_TAKEN):
            with nats_server.on_free_port(command, tmp_path / "nats.log"):
                pytest.fail("another process's listener counts as the server")


def _call(url: str, act: Callable[[Any], Awaitable[Any]]) -> Any:
    async def run() -> Any:
        client = await nats_py.connect(url)
        try:
            return await act(client.jetstream())
        finally:
            await client.close()

    return asyncio.run(run())


@pytest.mark.feature("ci-nats-test-stores")
@pytest.mark.parametrize(
    ("free", "on_disk", "in_memory"),
    [(nats_server.MEMORY_ROOM, False, True), (nats_server.MEMORY_ROOM - 1, False, False), (1 << 40, True, False)],
)
def test_a_store_lives_in_memory_while_it_has_room_and_is_found_again_after_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, free: int, on_disk: bool, in_memory: bool
) -> None:
    monkeypatch.delenv("CI", raising=False)
    folders = list[Path]()
    popen: Any = subprocess.Popen

    def launch(command: list[str], **options: Any) -> Any:
        folders.append(Path(command[command.index("-sd") + 1]))
        return popen(command, **options)

    monkeypatch.setattr(nats_server.subprocess, "Popen", launch)
    monkeypatch.setattr(nats_server.shutil, "disk_usage", Mock(return_value=SimpleNamespace(free=free)))
    store = tmp_path / "jetstream"
    larger_than_memory = StreamConfig(name="KEPT", subjects=["kept"], max_bytes=1 << 34)
    with nats_server.running(store, on_disk) as url:
        _call(url, lambda js: js.add_stream(larger_than_memory))
        _call(url, lambda js: js.publish("kept", b"before the restart"))
        assert store.exists() is not in_memory
    with nats_server.running(store, on_disk) as url:
        assert _call(url, lambda js: js.get_msg("KEPT", 1)).data == b"before the restart"

    if in_memory:
        assert all(folder.is_relative_to(nats_server.MEMORY) for folder in folders)
        assert not any(folder.parent.exists() for folder in folders)
    else:
        assert folders == [store, store]
