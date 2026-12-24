"""The warm ledger writer answers a ledger API request on its unix socket with the in process answer, as the caller
the request names, and leaves the same rows the in process call leaves."""

import json
import os
import signal
import socket
import stat
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import pytest

from hooks import config
from scripts import gates
from scripts.swarm_ledger import api_service, ledger_server, run, storage, warm_writer
from scripts.swarm_ledger.api import resources
from scripts.swarm_ledger.repository import host_entries, postgres, sqlite
from scripts.tick.adapters import database_ledger, writer_client

CONTENT = {"title": "Warm", "overview": "o", "phases": [{"title": "One", "description": "d"}]}
TASK = {
    "op": "task_add",
    "id": "warm-task",
    "by": "swarm",
    "task": "t1",
    "title": "Warm task",
    "lane": "eng",
    "phase": "p1",
}
COMMENT = {"op": "add", "id": "warm-comment", "by": "swarm", "thread": "phases/p1/comments", "text": "Landed"}
CLOCKS = frozenset({"at", "created_at", "updated_at"})
STALE = "0" * 64


@dataclass
class Twins:
    """Two ledgers made from the same content, and the write hooks each one fired."""

    here: str
    there: str
    fired: list[tuple[str, str]] = field(default_factory=list)

    def hooks(self, slug: str) -> list[str]:
        """The write hooks fired for ``slug``, in order."""
        return [hook for hook, fired in self.fired if fired == slug]


@pytest.fixture
def twins(monkeypatch: pytest.MonkeyPatch) -> Iterator[Twins]:
    """Twin ledgers in the shared test store, their inbox relay, doctor phrase and alert hooks recorded."""
    stem = f"warm-{uuid.uuid4().hex[:8]}"
    found = Twins(f"{stem}-here", f"{stem}-there")
    for slug in (found.here, found.there):
        storage.default().create(slug, CONTENT)
    for hook in ("relay_to_inbox", "doctor_phrase", "deliver_alerts"):
        monkeypatch.setattr(api_service, hook, lambda slug, state, hook=hook: found.fired.append((hook, slug)))
    monkeypatch.setattr(ledger_server.authority, "fence", lambda slug, epoch: None)
    with (
        patch("hooks._redis.get_redis", return_value=None),
        patch("scripts.gates.talk.Budget._marks", return_value=None),
    ):
        yield found


def same_revision(root: Path | str) -> str:
    """The revision of a checkout that never moves."""
    assert root == warm_writer.ROOT
    return "same"


@pytest.fixture(autouse=True)
def paced(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, float | None]]:
    """The scheduler waits a writer paces its checkout checks on, each slept for its interval."""
    waits: list[tuple[float, float | None]] = []

    def wait(interval: float, timeout: float | None = None) -> None:
        waits.append((interval, timeout))
        time.sleep(interval)

    monkeypatch.setattr(ledger_server, "scheduled_wait", wait)
    return waits


def answering(where: Path) -> bool:
    """Whether a writer accepts connections on ``where``."""
    try:
        warm_writer.connected(1.0, where).close()
    except OSError:
        return False
    return True


def serving(where: Path, stopped: threading.Event) -> threading.Thread:
    """A writer serving on ``where`` in a thread until ``stopped``, accepting connections."""
    served = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05), daemon=True)
    served.start()
    deadline = time.monotonic() + 10.0
    while not answering(where) and time.monotonic() < deadline:
        time.sleep(0.01)
    return served


def guarded(slug: str, path: str) -> dict[str, str]:
    """The write guard naming the revision ``path`` holds in ``slug``."""
    held, _ = storage.default().apply_ops(slug)
    return {path: resources.resource_revision(held, path)}


@pytest.fixture
def writer(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A warm writer answering on a socket in a short tmpfs folder."""
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    where = memory_path / "w.sock"
    stopped = threading.Event()
    served = serving(where, stopped)
    yield where
    stopped.set()
    served.join(10.0)


def over_socket(where: Path, slug: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, bytes]:
    """The status and body the writer on ``where`` answers one request with."""
    return writer_client.ask(writer_client.connected(10.0, where), slug, path, payload)


def in_process(slug: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, bytes]:
    """The status and body the in process call answers the same request with."""
    _, status, body = database_ledger.replied(slug, path, payload, database_ledger.written(path))
    return status, body


def unclocked(value: Any) -> Any:
    """``value`` with every clock reading blanked, since twin ledgers are written moments apart."""
    if isinstance(value, dict):
        return {key: None if key in CLOCKS else unclocked(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unclocked(item) for item in value]
    return value


def state(slug: str) -> Any:
    """The ledger state the shared store holds, its clock readings blanked."""
    held, _ = storage.default().apply_ops(slug)
    return unclocked(held)


def events(slug: str) -> list[tuple[Any, ...]]:
    """The event rows the shared store holds for ``slug``, their clock readings blanked."""
    repository: Any = storage.default()
    with repository.connect() as connection:
        rows = connection.execute(
            "SELECT key, revision, position, value FROM events WHERE slug=? ORDER BY position", (slug,)
        ).fetchall()
    return [(key, revision, position, unclocked(json.loads(value))) for key, revision, position, value in rows]


def raw(where: Path, sent: bytes) -> bytes:
    """Everything the writer on ``where`` replies to ``sent``."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10.0)
        sock.connect(str(where))
        sock.sendall(sent)
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as reply:
            return reply.read()


def recording(where: Path, reply: bytes) -> tuple[threading.Thread, list[bytes]]:
    """A one request server on ``where`` that records what it is sent and answers ``reply``."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(where))
    listener.listen(1)
    heard: list[bytes] = []

    def answer() -> None:
        with listener, listener.accept()[0] as conn, conn.makefile("rb") as sent:
            heard.append(sent.read())
            conn.sendall(reply)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    return thread, heard


@pytest.mark.feature("ledger-warm-writer")
def test_a_socket_write_returns_the_in_process_reply_and_leaves_the_same_rows(twins: Twins, writer: Path) -> None:
    payload = {"operation_id": "warm-op", "ops": [TASK, COMMENT], "guards": guarded(twins.here, "phases/p1/comments")}
    assert payload["guards"] == guarded(twins.there, "phases/p1/comments")
    with database_ledger.acting(""):
        expected = in_process(twins.here, "operations", payload)
        answered = over_socket(writer, twins.there, "operations", payload)
    assert expected[0] == 200
    assert answered == expected
    assert state(twins.there) == state(twins.here)
    assert events(twins.there) == events(twins.here)
    assert len(events(twins.here)) == 2
    assert twins.hooks(twins.there) == twins.hooks(twins.here) != []


@pytest.mark.feature("ledger-warm-writer")
def test_a_socket_read_returns_the_in_process_body(twins: Twins, writer: Path) -> None:
    with database_ledger.acting(""):
        in_process(twins.here, "operations", {"operation_id": "seed", "ops": [TASK], "guards": {}})
        expected = in_process(twins.here, "tasks")
        answered = over_socket(writer, twins.here, "tasks")
    assert answered == expected
    assert json.loads(expected[1])["data"][0]["id"] == "t1"


@pytest.mark.feature("ledger-warm-writer")
@pytest.mark.parametrize(
    ("caller", "payload", "status"),
    [
        ("", {"ops": [COMMENT]}, 400),
        ("eng@ab-1", {"operation_id": "warm-op", "ops": [COMMENT], "guards": {}}, 403),
        ("", {"operation_id": "warm-op", "ops": [COMMENT], "guards": {"phases/p1/comments": STALE}}, 409),
    ],
    ids=["schema", "authority", "revision"],
)
def test_a_refused_socket_write_returns_the_in_process_refusal_and_changes_no_row(
    twins: Twins, writer: Path, caller: str, payload: dict[str, Any], status: int
) -> None:
    before = state(twins.there)
    with database_ledger.acting(caller):
        expected = in_process(twins.here, "operations", payload)
        answered = over_socket(writer, twins.there, "operations", payload)
    assert expected[0] == status
    assert answered == expected
    assert state(twins.there) == before
    assert events(twins.there) == events(twins.here) == []


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_answers_as_the_caller_and_with_the_headers_the_request_names(
    writer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str, str, str, str, str]] = []

    def answer(found: Any, exchange: database_ledger.Exchange, slug: str, path: str) -> tuple[int, bytes]:
        worktree = str(exchange.headers.get("X-Ledger-Worktree"))
        seen.append(
            (database_ledger.principal(), worktree, slug, path, exchange.command, exchange.rfile.read().decode())
        )
        return 201, b'{"seen": 1}'

    monkeypatch.setattr(database_ledger, "answer", answer)
    monkeypatch.setattr(gates.Who, "from_env", classmethod(lambda cls: SimpleNamespace(name="eng@ab-2", pinned=True)))
    replies = []
    for caller in ("eng@ab-1", ""):
        asked = {
            "slug": "sw",
            "path": "operations",
            "payload": {"ops": []},
            "principal": caller,
            "headers": {"X-Ledger-Worktree": "%2Fcaller%2Ftree"},
        }
        replies.append(raw(writer, json.dumps(asked).encode()))
    assert database_ledger.principal() == "eng@ab-2"
    assert replies == [b'201\n{"seen": 1}'] * 2
    assert seen == [
        ("eng@ab-1", "%2Fcaller%2Ftree", "sw", "operations", "POST", '{"ops": []}'),
        ("", "%2Fcaller%2Ftree", "sw", "operations", "POST", '{"ops": []}'),
    ]


@pytest.mark.feature("ledger-warm-writer")
def test_ask_sends_the_caller_name_and_the_in_process_headers(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(memory_path)
    where = memory_path / "r.sock"
    for path, payload, headers in (
        ("operations", {"ops": []}, {"X-Ledger-Worktree": quote(os.getcwd())}),
        ("tasks", None, {}),
    ):
        thread, heard = recording(where, b'201\n{"ok": 1}')
        with database_ledger.acting("eng@ab-1"):
            answered = writer_client.ask(writer_client.connected(10.0, where), "sw", path, payload)
        thread.join(10.0)
        where.unlink()
        assert answered == (201, b'{"ok": 1}')
        assert json.loads(heard[0]) == {
            "slug": "sw",
            "path": path,
            "payload": payload,
            "principal": "eng@ab-1",
            "headers": headers,
        }


@pytest.mark.feature("ledger-warm-writer")
@pytest.mark.parametrize("reply", [b"", b"200"], ids=["nothing", "no-status-line"])
def test_ask_raises_when_the_writer_closes_without_an_answer(memory_path: Path, reply: bytes) -> None:
    where = memory_path / "r.sock"
    thread, _ = recording(where, reply)
    with pytest.raises(EOFError) as closed:
        writer_client.ask(writer_client.connected(10.0, where), "sw", "tasks", None)
    thread.join(10.0)
    assert closed.value.args == ("the ledger writer closed with no answer",)


class Outer:
    """A class that holds an error class."""

    class Inner(Exception):
        """An error class nested in another, rebuilt by its qualified name."""


@pytest.mark.feature("ledger-warm-writer")
def test_an_error_the_in_process_call_raises_is_raised_again_by_the_socket_caller(
    writer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(found: Any, exchange: database_ledger.Exchange, slug: str, path: str) -> tuple[int, bytes]:
        raise postgres.Refused(postgres.refusal(1, 2))

    monkeypatch.setattr(database_ledger, "answer", refused)
    with database_ledger.acting(""):
        with pytest.raises(postgres.Refused) as in_process_error:
            in_process("sw", "operations", {"ops": []})
        with pytest.raises(postgres.Refused) as socket_error:
            over_socket(writer, "sw", "operations", {"ops": []})
    assert socket_error.value.args == in_process_error.value.args == (postgres.refusal(1, 2),)


@pytest.mark.feature("ledger-warm-writer")
def test_a_raised_reply_names_the_error_class_and_its_arguments() -> None:
    assert warm_writer.raised(KeyError(Path("/x"), 2)) == (
        b'raised\n{"module": "builtins", "name": "KeyError", "args": ["/x", 2]}'
    )


@pytest.mark.feature("ledger-warm-writer")
def test_an_error_class_nested_in_another_is_rebuilt_by_its_qualified_name() -> None:
    error = writer_client.reraised(warm_writer.raised(Outer.Inner("deep", 3)).split(b"\n", 1)[1])
    assert type(error).__qualname__ == "Outer.Inner"
    assert error.args == ("deep", 3)


@pytest.mark.feature("ledger-warm-writer")
@pytest.mark.parametrize(
    ("module", "name", "args", "cause"),
    [
        ("nowhere", "Gone", ["x"], None),
        ("scripts.nowhere", "Gone", ["x"], ModuleNotFoundError),
        ("builtins", "KeyError.missing", ["x"], AttributeError),
        ("builtins", "UnicodeDecodeError", ["x"], TypeError),
        ("builtins", "str", ["x"], None),
        ("os", "system", ["exit 0"], None),
    ],
    ids=["foreign-module", "module", "name", "arguments", "not-an-error", "callable"],
)
def test_an_error_the_caller_cannot_rebuild_is_raised_as_a_runtime_error_naming_it(
    module: str, name: str, args: list[str], cause: type[Exception] | None
) -> None:
    error = writer_client.reraised(json.dumps({"module": module, "name": name, "args": args}).encode())
    assert type(error) is RuntimeError
    assert error.args == (f"the ledger writer raised {module}.{name}: {args}",)
    assert type(error.__cause__) is (type(None) if cause is None else cause)


CALLED: list[str] = []


def called(text: str) -> str:
    """A callable that is not an error class and records each call."""
    CALLED.append(text)
    return text


@pytest.mark.feature("ledger-warm-writer")
def test_a_reply_naming_a_callable_that_is_not_an_error_class_never_calls_it() -> None:
    error = writer_client.reraised(json.dumps({"module": __name__, "name": "called", "args": ["x"]}).encode())
    assert CALLED == []
    assert type(error) is RuntimeError
    assert error.__cause__ is None


@pytest.mark.feature("ledger-warm-writer")
def test_a_connection_fails_where_no_writer_listens_and_carries_its_timeout(memory_path: Path, writer: Path) -> None:
    stale = memory_path / "stale.sock"
    left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    left.bind(str(stale))
    left.close()
    with pytest.raises(FileNotFoundError):
        warm_writer.connected(10.0, memory_path / "none.sock")
    with pytest.raises(ConnectionRefusedError):
        warm_writer.connected(10.0, stale)
    with warm_writer.connected(2.5, writer) as sock:
        assert sock.gettimeout() == 2.5


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_socket_is_owner_only_in_the_agentihooks_home(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", memory_path)
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    previous = os.umask(0o022)
    stopped = threading.Event()
    served = serving(warm_writer.socket_path(), stopped)
    try:
        with database_ledger.acting(""):
            answered = writer_client.ask(writer_client.connected(10.0), "warm-missing", "tasks", None)
            assert answered == in_process("warm-missing", "tasks")
        assert answered[0] == 404
        assert os.umask(0o022) == 0o022
        mode = (memory_path / "ledger-writer.sock").stat().st_mode
        assert stat.S_ISSOCK(mode)
        assert stat.S_IMODE(mode) == 0o600
    finally:
        os.umask(previous)
        stopped.set()
    served.join(10.0)
    assert not served.is_alive()
    assert not (memory_path / "ledger-writer.sock").exists()


@pytest.mark.feature("ledger-warm-writer")
def test_a_second_writer_on_a_live_socket_returns_one_and_leaves_the_first_answering(
    writer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert warm_writer.serve(writer, threading.Event(), 0.05) == 1
    assert f"a ledger writer already answers on {writer}" in capsys.readouterr().err
    with database_ledger.acting(""):
        assert over_socket(writer, "warm-missing", "tasks")[0] == 404


@pytest.mark.feature("ledger-warm-writer")
def test_a_stale_socket_file_is_replaced_by_a_new_writer(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    where = memory_path / "w.sock"
    left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    left.bind(str(where))
    left.close()
    stopped = threading.Event()
    served = serving(where, stopped)
    try:
        with database_ledger.acting(""):
            assert over_socket(where, "warm-missing", "tasks")[0] == 404
    finally:
        stopped.set()
    served.join(10.0)
    assert not served.is_alive()


@pytest.mark.feature("ledger-warm-writer")
def test_a_writer_that_cannot_open_its_store_closes_and_removes_its_socket(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> Any:
        raise OSError("store down")

    monkeypatch.setattr(warm_writer, "revision", same_revision)
    monkeypatch.setattr(database_ledger, "services", unavailable)
    where = memory_path / "w.sock"
    with pytest.raises(OSError, match="store down"):
        warm_writer.serve(where, threading.Event(), 0.05)
    assert not where.exists()


@pytest.mark.feature("ledger-warm-writer")
def test_a_writer_whose_socket_file_was_removed_still_returns_cleanly(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    where = memory_path / "w.sock"
    stopped = threading.Event()
    codes: list[int] = []
    served = threading.Thread(target=lambda: codes.append(warm_writer.serve(where, stopped, 0.05)), daemon=True)
    served.start()
    deadline = time.monotonic() + 10.0
    while not answering(where) and time.monotonic() < deadline:
        time.sleep(0.01)
    where.unlink()
    stopped.set()
    served.join(10.0)
    assert codes == [0]


@pytest.mark.feature("ledger-warm-writer")
def test_a_writer_too_busy_to_accept_keeps_its_socket(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(timeout: float, where: Path | None = None) -> socket.socket:
        raise TimeoutError("timed out")

    where = memory_path / "w.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(where))
        listener.listen(1)
        monkeypatch.setattr(warm_writer, "connected", busy)
        assert warm_writer.bound(where) is None
        assert stat.S_ISSOCK(where.stat().st_mode)


@pytest.mark.feature("ledger-warm-writer")
def test_a_client_that_never_finishes_sending_cannot_hold_the_writer_open(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    monkeypatch.setattr(warm_writer.Answering, "timeout", 0.2)
    where = memory_path / "w.sock"
    stopped = threading.Event()
    served = serving(where, stopped)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stalled:
        stalled.connect(str(where))
        stalled.sendall(b'{"slug"')
        stopped.set()
        served.join(10.0)
        assert not served.is_alive()


@pytest.mark.feature("ledger-writer-copy-behind-reply")
def test_a_serving_writer_saves_host_copies_behind_its_replies_until_it_ends(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    copies = host_entries.Copies(memory_path / "entries", "database")
    monkeypatch.setattr(sqlite.SQLiteLedgerRepository, "copies", copies)
    where, stopped = memory_path / "w.sock", threading.Event()
    served = serving(where, stopped)
    assert raw(where, b"") == b""
    assert copies.worker is not None
    stopped.set()
    served.join(10.0)
    assert not served.is_alive()
    assert copies.worker is None


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_paces_probes_and_reads_by_its_named_windows() -> None:
    assert (warm_writer.CHECK_S, warm_writer.PROBE_S, warm_writer.READ_S) == (5.0, 1.0, 10.0)
    assert warm_writer.Answering.timeout == warm_writer.READ_S


@pytest.mark.feature("ledger-warm-writer")
def test_a_connection_that_sends_nothing_gets_no_reply_and_no_error(
    writer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert raw(writer, b"") == b""
    with database_ledger.acting(""):
        assert over_socket(writer, "warm-missing", "tasks")[0] == 404
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_finishes_a_request_in_flight_then_returns_once_the_checkout_moves(
    memory_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    paced: list[tuple[float, float | None]],
) -> None:
    checkout = ["one"]

    def revision(root: Path | str) -> str:
        assert root == warm_writer.ROOT
        return checkout[0]

    entered, release = threading.Event(), threading.Event()

    def replied(slug: str, path: str, payload: Any, extra: Any) -> tuple[Any, int, bytes]:
        entered.set()
        release.wait(10.0)
        return None, 200, b'{"late": 1}'

    monkeypatch.setattr(warm_writer, "revision", revision)
    monkeypatch.setattr(database_ledger, "replied", replied)
    where = memory_path / "w.sock"
    stopped, returned = threading.Event(), threading.Event()
    codes: list[int] = []

    def serve() -> None:
        codes.append(warm_writer.serve(where, stopped, 0.05))
        returned.set()

    threading.Thread(target=serve, daemon=True).start()
    answers: list[tuple[int, bytes]] = []
    deadline = time.monotonic() + 10.0
    while not where.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    asking = threading.Thread(target=lambda: answers.append(over_socket(where, "sw", "tasks")), daemon=True)
    asking.start()
    try:
        assert entered.wait(10.0)
        checkout[0] = "two"
        assert not returned.wait(0.3)
        release.set()
        assert returned.wait(10.0)
    finally:
        release.set()
        stopped.set()
    asking.join(10.0)
    assert answers == [(200, b'{"late": 1}')]
    assert codes == [0]
    assert paced
    assert set(paced) == {(0.05, 0.05)}
    assert not where.exists()
    assert f"the ledger writer {os.getpid()} restarts: the checkout moved from one to two" in capsys.readouterr().err


@pytest.mark.feature("ledger-warm-writer")
@pytest.mark.parametrize(
    ("current", "moved"), [("", False), ("one", False), ("two", True)], ids=["none", "same", "new"]
)
def test_the_checkout_moves_only_to_a_new_revision(monkeypatch: pytest.MonkeyPatch, current: str, moved: bool) -> None:
    monkeypatch.setattr(warm_writer, "revision", lambda root: current)
    assert warm_writer.moved("one") is moved


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_command_serves_the_home_socket_until_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    served: list[tuple[Path, threading.Event, list[str]]] = []

    def serve(where: Path, stopped: threading.Event) -> int:
        served.append((where, stopped, list(sys.argv)))
        return 0

    monkeypatch.setattr(warm_writer, "serve", serve)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run(["writer", "serve"]) == 0
        handler: Any = signal.getsignal(signal.SIGTERM)
        handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    [(where, stopped, argv)] = served
    assert where == warm_writer.socket_path()
    assert stopped.is_set()
    assert argv == ["agentihooks ledger writer", "serve"]


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_command_names_itself_and_takes_only_serve(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as helped:
        run(["writer", "--help"])
    shown = capsys.readouterr().out
    assert helped.value.code == 0
    assert shown.startswith("usage: agentihooks ledger writer [-h] {serve}\n")
    assert "\nRun this host's warm ledger writer.\n" in shown
    with pytest.raises(SystemExit) as refused:
        run(["writer", "stop"])
    refusal = capsys.readouterr().err
    assert refused.value.code == 2
    assert "argument action: invalid choice:" in refusal
    assert "stop" in refusal


@pytest.mark.feature("ledger-warm-writer")
def test_a_new_writer_probes_its_own_socket_within_the_probe_window(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probes: list[tuple[float, Path | None]] = []

    def missing(timeout: float, where: Path | None = None) -> socket.socket:
        probes.append((timeout, where))
        raise FileNotFoundError(where)

    monkeypatch.setattr(warm_writer, "connected", missing)
    where = memory_path / "w.sock"
    server = warm_writer.bound(where)
    assert server is not None
    server.server_close()
    where.unlink()
    assert probes == [(warm_writer.PROBE_S, where)]


@pytest.mark.feature("ledger-name-from-warm-writer")
def test_the_writer_answers_the_name_the_swarm_holds_now(writer: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.swarm.naming.resolve_name", lambda name: f"{name}-now")
    sock = writer_client.connected(10.0, writer)
    status, body = writer_client.ask(sock, "", writer_client.NAMES, {"name": "eng@ab-1"})
    assert (status, json.loads(body)) == (200, {"name": "eng@ab-1-now"})
