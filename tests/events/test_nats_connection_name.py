import asyncio
import json
import socket
import sys
from multiprocessing import connection
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import nats as library
import pytest

from hooks import _async
from scripts.events import nats, request_counts
from scripts.events.config import BusConfig
from scripts.hive import account_push
from scripts.inbox import channel
from scripts.stream_keeper import service
from scripts.swarm_v2 import backup_jetstream
from scripts.tick import cpu_worker
from tests.held_port import held_port

from . import nats_server

pytestmark = pytest.mark.unit
URL = "nats://127.0.0.1:1"
NAME = "agentihooks hub@hub-0"


class Reached(Exception):
    pass


@pytest.fixture(autouse=True)
def hub(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["/opt/venv/bin/agentihooks", "hub", "run"])
    monkeypatch.setattr(socket, "gethostname", lambda: "hub-0")


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The options of every connect of the library, which reaches no server."""
    options: list[dict[str, Any]] = []

    async def connect(url: str, **kwargs: Any) -> None:
        options.append(kwargs)
        raise Reached

    monkeypatch.setattr(library, "connect", connect)
    return options


@pytest.mark.parametrize("reconnect", [False, True])
@pytest.mark.feature("bus-connection-names-program-and-host")
def test_a_bus_connection_names_its_program_and_its_host(reconnect: bool) -> None:
    assert nats.connect_options(BusConfig(backend="nats", reconnect=reconnect)).get("name") == NAME


@pytest.mark.parametrize(
    ("argv", "program"),
    [
        (["/app/scripts/swarm/refresh_job.py", "some-swarm"], "refresh_job.py"),
        (["/app/scripts/probe.py", "t-some-task"], "probe.py"),
        (["agentihooks ledger watch", "some-swarm"], "agentihooks ledger watch"),
        (["/app/scripts/stream_keeper/__main__.py", "someaccount"], "stream_keeper"),
    ],
)
@pytest.mark.feature("bus-connection-names-program-and-host")
def test_a_value_given_to_a_program_never_reaches_the_name(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], program: str
) -> None:
    monkeypatch.setattr(sys, "argv", argv)
    assert nats.connect_options(BusConfig(backend="nats")).get("name") == f"{program}@hub-0"
    assert request_counts.program() == f"{program} {argv[1]}"


@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_connection_list_of_a_server_shows_the_name(tmp_path: Path) -> None:
    watched: list[int] = []

    def command(port: int) -> list[str]:
        watched.append(held_port())
        place = ["-a", "127.0.0.1", "-p", str(port), "-m", str(watched[-1])]
        return [nats_server.binary(), "-js", "-sd", str(tmp_path / "store"), *place]

    with nats_server.on_free_port(command, tmp_path / "server.log") as port:
        opened = nats.open_bus(BusConfig(backend="nats", url=f"nats://127.0.0.1:{port}"))
        try:
            with urlopen(f"http://127.0.0.1:{watched[-1]}/connz", timeout=5) as answer:
                listed = json.load(answer)["connections"]
        finally:
            opened.close()
    assert [one.get("name") for one in listed] == [NAME]


@pytest.mark.parametrize(("held", "name"), [({}, NAME), ({"name": "its own"}, "its own")])
@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_stream_keeper_names_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: dict[str, Any], name: str
) -> None:
    options: list[dict[str, Any]] = []

    class Connection:
        async def connect(self, url: str, **kwargs: Any) -> None:
            options.append(kwargs)

    monkeypatch.setattr(service, "Client", Connection)
    settings = service.Settings(url=URL, monitors={}, stores={}, rescue=tmp_path, binary="", connect=held)
    asyncio.run(service.connected(service.Keeper(settings, lambda line: None)))
    assert options == [{"max_reconnect_attempts": -1, "reconnect_time_wait": 1, "name": name}]


@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_backup_names_its_connection(sent: list[dict[str, Any]]) -> None:
    async def work(bus: object) -> None:
        raise AssertionError("no server was reached")

    with pytest.raises(Reached):
        asyncio.run(backup_jetstream._session(backup_jetstream.Server(URL), work))
    assert sent == [{"allow_reconnect": False, "name": NAME}]


@pytest.mark.feature("bus-connection-names-program-and-host")
def test_an_account_update_names_its_connection(sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    def login(credentials: str) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(nats, "auth_options", login)
    with pytest.raises(Reached):
        asyncio.run(account_push.connect(URL, "", 3.0))
    assert sent == [{"allow_reconnect": False, "connect_timeout": 3.0, "name": NAME}]


@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_inbox_channel_names_its_program_though_it_starts_from_inline_code(monkeypatch: pytest.MonkeyPatch) -> None:
    named: list[object] = []

    def connect() -> None:
        named.append(nats.connect_options(BusConfig(backend="nats")).get("name"))
        raise Reached

    monkeypatch.setattr(sys, "argv", ["-c"])
    monkeypatch.setattr(channel, "identity", lambda: "engineer@some-host")
    monkeypatch.setattr(channel, "connect", connect)
    with pytest.raises(Reached):
        channel.main()
    assert named == ["inbox-channel@hub-0"]


@pytest.mark.parametrize(
    ("code", "words", "started", "program"),
    [
        (_async._WORKER, ["/logs/async-job-1", "60", "t-some-task"], "hooks._async.run_job", "hook-job"),
        (cpu_worker.ENTRYPOINT, ["3", json.dumps(sys.path), "one.job"], "scripts.tick.cpu_worker.serve", "tick-worker"),
    ],
)
@pytest.mark.feature("bus-connection-names-program-and-host")
def test_a_process_started_from_inline_code_names_its_program(
    monkeypatch: pytest.MonkeyPatch, code: str, words: list[str], started: str, program: str
) -> None:
    named: list[object] = []

    def start(*given: object) -> None:
        named.append(nats.connect_options(BusConfig(backend="nats")).get("name"))

    def opened(descriptor: int) -> int:
        return descriptor

    monkeypatch.setattr(sys, "argv", ["-c", *words])
    monkeypatch.setattr(connection, "Connection", opened)
    monkeypatch.setattr(started, start)
    exec(code, {})
    assert named == [f"{program}@hub-0"]
