"""A command line ledger write goes to this host's warm writer socket and loads neither the ledger API service, the
ledger server nor the database ledger adapter when the writer answers."""

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import quote

import pytest

from hooks import config
from scripts.swarm import timing
from scripts.swarm_ledger import hosted_probe, ledger, warm_writer
from scripts.tick.adapters import database_ledger, writer_client
from tests.tick.test_database_ledger_writer_route import IN_PROCESS, Answers, asked, writer

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[2]
WRITTEN = b'201\n{"data": {"answered": "writer"}}'
HEAVY = (
    "scripts.swarm_ledger.api_service",
    "scripts.swarm_ledger.ledger_server",
    "scripts.tick.adapters.database_ledger",
)
SLIM_WRITE = (
    "import json, sys\n"
    "from scripts.swarm_ledger import ledger\n"
    "ledger.BASE = 'in-process'\n"
    "reply = ledger.client('sw', 5.0).request('sw', 'operations', {'ops': []})\n"
    f"print(json.dumps([reply, [name for name in {HEAVY!r} if name in sys.modules]]))\n"
)


@pytest.fixture
def home(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A short agentihooks home on tmpfs, so the writer socket path fits a unix socket address."""
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", memory_path)
    monkeypatch.chdir(memory_path)
    return memory_path


@pytest.mark.feature("ledger-slim-write-client")
def test_a_command_line_client_write_goes_to_the_host_writer_socket(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers()
    monkeypatch.setattr(database_ledger, "answered", answers)
    thread, heard = writer(warm_writer.socket_path(), WRITTEN)
    with database_ledger.acting("eng@ab-1"):
        reply = ledger.client("sw", 5.0).request("sw", "operations", {"ops": []})
    thread.join(10.0)
    assert reply == {"data": {"answered": "writer"}}
    assert answers.calls == []
    worktree = {"X-Ledger-Worktree": quote(os.getcwd())}
    assert heard == [asked("sw", "operations", {"ops": []}, "eng@ab-1", worktree)]


@pytest.mark.feature("ledger-slim-write-client")
def test_a_command_line_client_write_runs_in_process_when_no_writer_listens(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers()
    monkeypatch.setattr(database_ledger, "answered", answers)
    reply = ledger.client("sw", 5.0).request("sw", "operations", {"ops": []})
    assert reply == IN_PROCESS
    assert answers.calls == [("sw", "operations", {"ops": []})]


@pytest.mark.feature("ledger-slim-write-client")
def test_a_command_line_client_write_inside_a_tick_pass_runs_in_process_while_a_writer_listens(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers()
    monkeypatch.setattr(database_ledger, "answered", answers)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(warm_writer.socket_path()))
    listener.listen(1)
    token = timing.PASS.set({"pass_id": "p1", "failed_steps": []})
    try:
        with timing.tick("sw"):
            reply = ledger.client("sw", 5.0).request("sw", "operations", {"ops": []})
    finally:
        timing.PASS.reset(token)
    assert reply == IN_PROCESS
    assert answers.calls == [("sw", "operations", {"ops": []})]
    listener.setblocking(False)
    with listener, pytest.raises(BlockingIOError):
        listener.accept()


@pytest.mark.feature("ledger-slim-write-client")
def test_a_command_line_client_write_the_writer_holds_past_the_client_timeout_raises_a_timeout(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = Answers()
    monkeypatch.setattr(database_ledger, "answered", answers)
    released = threading.Event()
    thread, heard = writer(warm_writer.socket_path(), b"", released)
    try:
        with pytest.raises(TimeoutError) as lost:
            ledger.client("sw", 0.2).request("sw", "tasks")
    finally:
        released.set()
    thread.join(10.0)
    assert type(lost.value.__cause__) is TimeoutError
    assert answers.calls == []
    assert [json.loads(sent)["path"] for sent in heard] == ["tasks"]


@pytest.mark.feature("ledger-slim-write-client")
def test_a_command_line_client_addresses_the_ledger_server_its_slug_selects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "BASE", "")
    monkeypatch.delenv(hosted_probe.HOSTED_ENV, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "other")
    monkeypatch.setenv("SWARM_URL", "https://hosted.example")
    assert ledger.base("sw") != "https://hosted.example"
    assert ledger.client("sw", 5.0).base == ledger.base("sw")


@pytest.mark.feature("ledger-slim-write-client")
def test_a_fresh_interpreter_write_through_a_live_writer_leaves_the_api_service_and_ledger_server_unloaded(
    home: Path,
) -> None:
    thread, heard = writer(warm_writer.socket_path(), WRITTEN)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))}
    env["AGENTIHOOKS_HOME"] = str(home)
    root = ROOT.parent if ROOT.name == "mutants" else ROOT
    done = subprocess.run(
        [sys.executable, "-c", SLIM_WRITE], cwd=root, env=env, capture_output=True, text=True, check=False, timeout=60
    )
    thread.join(10.0)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.splitlines()[-1]) == [{"data": {"answered": "writer"}}, []]
    assert [json.loads(sent)["path"] for sent in heard] == ["operations"]


def looked_up(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names this process looks up in the names store itself, each held under its upper case."""
    asked_here: list[str] = []
    monkeypatch.setattr("scripts.swarm.naming.resolve_name", lambda name: asked_here.append(name) or name.upper())
    return asked_here


@pytest.mark.feature("ledger-name-from-warm-writer")
def test_a_ledger_command_asks_the_host_writer_for_its_name_and_opens_no_names_store(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = looked_up(monkeypatch)
    thread, heard = writer(warm_writer.socket_path(), b'200\n{"name": "eng@ab-2"}')
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "eng@ab-1")
    ran: list[str] = []
    monkeypatch.setattr(ledger, "cmd_status", lambda args: ran.append(args.name))
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", "sw", "--as", "eng@ab-1", "status"])
    ledger.main()
    thread.join(10.0)
    assert ran == ["eng@ab-2"]
    assert here == []
    assert [(json.loads(sent)["path"], json.loads(sent)["payload"]) for sent in heard] == [
        ("names", {"name": "eng@ab-1"})
    ]


@pytest.mark.feature("ledger-name-from-warm-writer")
@pytest.mark.parametrize(
    "reply",
    [None, b"404\n{}", b"", b"200\nnot json", warm_writer.raised(LookupError("names store"))],
    ids=["none", "older", "closed", "garbled", "raised"],
)
def test_a_name_no_writer_answers_is_looked_up_from_the_command(
    home: Path, monkeypatch: pytest.MonkeyPatch, reply: bytes | None
) -> None:
    here = looked_up(monkeypatch)
    if reply is not None:
        writer(warm_writer.socket_path(), reply)
    assert writer_client.resolved("eng@ab-1", 5.0) == "ENG@AB-1"
    assert here == ["eng@ab-1"]


@pytest.mark.feature("ledger-name-from-warm-writer")
def test_a_writer_that_holds_the_name_question_is_given_up_after_the_name_timeout(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = looked_up(monkeypatch)
    waited: list[float] = []
    connected = writer_client.connected
    monkeypatch.setattr(writer_client, "connected", lambda timeout: waited.append(timeout) or connected(0.2))
    released = threading.Event()
    writer(warm_writer.socket_path(), b"", released)
    try:
        assert writer_client.resolved("eng@ab-1") == "ENG@AB-1"
    finally:
        released.set()
    assert waited == [writer_client.NAME_TIMEOUT]
    assert here == ["eng@ab-1"]


@pytest.mark.feature("ledger-name-from-warm-writer")
def test_a_name_asked_inside_a_tick_pass_never_goes_to_the_writer(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    here = looked_up(monkeypatch)
    monkeypatch.setattr(writer_client, "connected", lambda timeout: pytest.fail("asked the writer inside a tick pass"))
    token = timing.PASS.set({"pass_id": "p1", "failed_steps": []})
    try:
        assert writer_client.resolved("eng@ab-1", 5.0) == "ENG@AB-1"
    finally:
        timing.PASS.reset(token)
    assert here == ["eng@ab-1"]
