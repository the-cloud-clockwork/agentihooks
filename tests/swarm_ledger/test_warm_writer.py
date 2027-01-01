"""The warm ledger writer answers a ledger API request on its unix socket with the in process answer, as the caller
the request names, and leaves the same rows the in process call leaves."""

import json
import os
import select
import signal
import socket
import stat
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
CLOCKS = frozenset({"added_at", "at", "created_at", "updated_at"})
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
        patch("scripts.swarm.store.shared_client", return_value=None),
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
def test_the_writer_finishes_a_request_in_flight_then_returns_once_stopped(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch, paced: list[tuple[float, float | None]]
) -> None:
    entered, release = threading.Event(), threading.Event()

    def replied(slug: str, path: str, payload: Any, extra: Any) -> tuple[Any, int, bytes]:
        entered.set()
        release.wait(10.0)
        return None, 200, b'{"late": 1}'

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
        stopped.set()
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


@pytest.mark.feature("ledger-warm-writer")
@pytest.mark.parametrize(
    ("current", "moved"), [("", False), ("one", False), ("two", True)], ids=["none", "same", "new"]
)
def test_the_checkout_moves_only_to_a_new_revision(monkeypatch: pytest.MonkeyPatch, current: str, moved: bool) -> None:
    monkeypatch.setattr(warm_writer, "revision", lambda root: current)
    assert warm_writer.moved("one") is moved


@pytest.mark.feature("ledger-warm-writer")
def test_the_writer_command_serves_the_home_socket_until_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    served: list[tuple[str, Path, threading.Event, int | None]] = []

    def serve(where: Path, stopped: threading.Event, *, ready: int | None) -> int:
        served.append(("serve", where, stopped, ready))
        return 0

    def supervise(where: Path, stopped: threading.Event) -> int:
        served.append(("supervise", where, stopped, None))
        return 0

    checkout = [""]
    monkeypatch.setattr(warm_writer, "revision", lambda root: checkout[0])
    monkeypatch.setattr(warm_writer, "serve", serve)
    monkeypatch.setattr(warm_writer, "supervise", supervise)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        for revision, extra in (("", []), ("one", []), ("one", ["--ready", "7"])):
            checkout[0] = revision
            assert run(["writer", "serve", *extra]) == 0
            handler: Any = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert [(name, ready) for name, _, _, ready in served] == [("serve", None), ("supervise", None), ("serve", 7)]
    assert all(where == warm_writer.socket_path() and stopped.is_set() for _, where, stopped, _ in served)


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


@dataclass
class Loads:
    """The ledgers read from this host's saved copies; a read of ``slug`` waits until released."""

    slug: str
    read: list[str] = field(default_factory=list)
    begun: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    broken: bool = False


@pytest.fixture
def loads(twins: Twins, memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Loads]:
    """A host that saved a copy of one twin ledger, ``there``, and has loaded none."""
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    copies = host_entries.Copies(memory_path / "entries", "database")
    monkeypatch.setattr(sqlite.SQLiteLedgerRepository, "copies", copies)
    found = Loads(twins.there)
    repository: Any = storage.default()
    repository.forget()
    repository.current(twins.there)
    repository.forget()
    adopt = copies.adopt

    def adopted(slug: str, generation: int) -> Any:
        found.read.append(slug)
        if slug == found.slug:
            found.begun.set()
            found.release.wait(10.0)
            if found.broken:
                raise OSError("copy unreadable")
        return adopt(slug, generation)

    monkeypatch.setattr(copies, "adopt", adopted)
    yield found
    found.release.set()


def commented(where: Path, slug: str) -> int:
    """The status the writer on ``where`` answers one comment on ``slug`` with."""
    payload = {"operation_id": uuid.uuid4().hex, "ops": [COMMENT], "guards": guarded(slug, "phases/p1/comments")}
    with database_ledger.acting(""):
        return over_socket(where, slug, "operations", payload)[0]


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_starting_writer_takes_no_request_until_its_saved_ledgers_are_loaded(
    twins: Twins, loads: Loads, memory_path: Path
) -> None:
    where, stopped = memory_path / "w.sock", threading.Event()
    served = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05), daemon=True)
    served.start()
    try:
        assert loads.begun.wait(10.0)
        assert not where.exists()
        loads.release.set()
        deadline = time.monotonic() + 10.0
        while not answering(where) and time.monotonic() < deadline:
            time.sleep(0.01)
        repository: Any = storage.default()
        assert repository.current(twins.there).writer is not None
        assert commented(where, twins.there) == 200
        assert loads.read == [twins.there]
    finally:
        loads.release.set()
        stopped.set()
    served.join(10.0)
    assert not served.is_alive()


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_write_sent_while_the_next_writer_loads_is_answered_by_the_one_before(
    twins: Twins, loads: Loads, memory_path: Path
) -> None:
    where = memory_path / "w.sock"
    ending, stopped = threading.Event(), threading.Event()
    loads.release.set()
    before = serving(where, ending)
    loads.begun.clear()
    loads.release.clear()
    repository: Any = storage.default()
    repository.forget()
    closing, ready = os.pipe()
    after = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05, ready), daemon=True)
    after.start()
    try:
        assert loads.begun.wait(10.0)
        assert commented(where, twins.here) == 200
        assert select.select([closing], [], [], 0)[0] == []
        loads.release.set()
        assert select.select([closing], [], [], 10.0)[0] == [closing]
        assert os.read(closing, 1) == b""
        ending.set()
        before.join(10.0)
        assert not before.is_alive()
        assert commented(where, twins.there) == 200
    finally:
        os.close(closing)
        loads.release.set()
        ending.set()
        stopped.set()
    after.join(10.0)
    assert not after.is_alive()
    assert not where.exists()


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_writer_whose_socket_another_writer_took_ends_by_itself(loads: Loads, memory_path: Path) -> None:
    where = memory_path / "w.sock"
    loads.release.set()
    before = serving(where, threading.Event())
    closing, ready = os.pipe()
    stopped = threading.Event()
    after = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05, ready), daemon=True)
    after.start()
    try:
        before.join(10.0)
        assert not before.is_alive()
        assert answering(where)
    finally:
        os.close(closing)
        stopped.set()
    after.join(10.0)
    assert not after.is_alive()


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_writer_that_loses_its_socket_as_it_starts_ends_and_leaves_the_socket_of_the_other(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where, stopped = memory_path / "w.sock", threading.Event()
    bound, rivals = warm_writer.bound, []

    def outrun(path: Path, taking: bool = False) -> Any:
        server = bound(path, taking)
        rivals.append(bound(path, taking=True))
        return server

    monkeypatch.setattr(warm_writer, "bound", outrun)
    served = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05), daemon=True)
    served.start()
    served.join(10.0)
    ended = not served.is_alive()
    stopped.set()
    served.join(10.0)
    try:
        assert ended
        assert answering(where)
    finally:
        for rival in rivals:
            rival.server_close()


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_writer_that_cannot_load_a_saved_ledger_still_answers(
    twins: Twins, loads: Loads, memory_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    where, stopped = memory_path / "w.sock", threading.Event()
    loads.broken = True
    loads.release.set()
    served = serving(where, stopped)
    try:
        assert f"ledger {twins.there} was not loaded before the writer started" in caplog.text
        loads.broken = False
        assert commented(where, twins.there) == 200
    finally:
        stopped.set()
    served.join(10.0)
    assert not served.is_alive()


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_writer_on_a_host_with_no_ledger_database_answers(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = sqlite.SQLiteLedgerRepository(memory_path / "empty" / sqlite.DATABASE)
    repository.copies = host_entries.Copies(memory_path / "entries", "database")
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    monkeypatch.setattr(database_ledger, "services", lambda: SimpleNamespace(repository=repository))
    where, stopped = memory_path / "w.sock", threading.Event()
    served = serving(where, stopped)
    try:
        assert raw(where, b"") == b""
    finally:
        stopped.set()
    served.join(10.0)
    assert not served.is_alive()


CHILD = """
import os, signal, sys, time
def say(word):
    with open({log!r}, "a") as log:
        log.write(word + " " + str(os.getpid()) + "\\n")
def end(signum, frame):
    say("ended")
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
say("started")
if os.path.exists({broken!r}):
    sys.exit(3)
time.sleep(0.2)
say("ready")
os.close(int(sys.argv[-1]))
while True:
    time.sleep(0.01)
"""


@dataclass
class Children:
    """The writers a supervisor starts, each a process that logs its start, readiness and end."""

    log: Path
    broken: Path
    checkout: str = "one"

    def words(self) -> list[str]:
        """What the writers logged, in order."""
        return [line.split()[0] for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def logged(self, count: int) -> list[str]:
        """What the writers logged once they logged ``count`` lines, or after ten seconds."""
        deadline = time.monotonic() + 10.0
        while len(self.words()) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.words()


@pytest.fixture
def children(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> Children:
    """A supervisor's writers replaced by logging processes, on a checkout a test can move."""
    found = Children(memory_path / "log", memory_path / "broken")
    monkeypatch.setattr(warm_writer, "COMMAND", CHILD.format(log=str(found.log), broken=str(found.broken)))
    monkeypatch.setattr(warm_writer, "revision", lambda root: found.checkout)
    return found


def supervising(where: Path, stopped: threading.Event) -> tuple[threading.Thread, list[int]]:
    """A supervisor on ``where`` in a thread, and the code it returns."""
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(warm_writer.supervise(where, stopped, 0.05)), daemon=True)
    thread.start()
    return thread, codes


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_moved_checkout_ends_the_running_writer_only_once_the_next_one_is_ready(
    children: Children, memory_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stopped = threading.Event()
    supervisor, codes = supervising(memory_path / "w.sock", stopped)
    try:
        assert children.logged(2) == ["started", "ready"]
        children.checkout = "two"
        assert children.logged(5) == ["started", "ready", "started", "ready", "ended"]
    finally:
        stopped.set()
    supervisor.join(10.0)
    assert children.words() == ["started", "ready", "started", "ready", "ended", "ended"]
    assert codes == [0]
    assert f"the ledger writer {os.getpid()} restarts: the checkout moved from one to two" in capsys.readouterr().err


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_next_writer_that_fails_ends_the_supervisor_with_its_code_for_the_service_to_start_again(
    children: Children, memory_path: Path
) -> None:
    supervisor, codes = supervising(memory_path / "w.sock", threading.Event())
    assert children.logged(2) == ["started", "ready"]
    children.broken.touch()
    children.checkout = "two"
    supervisor.join(10.0)
    assert codes == [3]
    assert children.words() == ["started", "ready", "started", "ended"]


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_supervisor_starts_no_writer_beside_one_that_already_answers(
    children: Children, writer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert warm_writer.supervise(writer, threading.Event(), 0.05) == 1
    assert f"a ledger writer already answers on {writer}" in capsys.readouterr().err
    assert children.words() == []


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
def test_a_supervised_writer_answers_on_the_home_socket(memory_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(memory_path))
    monkeypatch.setattr(warm_writer, "revision", same_revision)
    where, stopped = memory_path / writer_client.NAME, threading.Event()
    supervisor, codes = supervising(where, stopped)
    deadline = time.monotonic() + 60.0
    while not answering(where) and supervisor.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        assert answering(where)
    finally:
        stopped.set()
    supervisor.join(30.0)
    assert codes == [0]
    assert not where.exists()
