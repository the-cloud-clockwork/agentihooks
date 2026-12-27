import http.client
import io
import socket
import ssl
import threading
import urllib.error
import urllib.request
from email.message import Message
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.old_volume import OldKeys
from scripts.storage import errors
from scripts.swarm import gate_wait, redis_grace, store
from tests.helpers.endpoint_errors import plain_port

pytestmark = pytest.mark.unit

URL = "https://ledger.example.test"
HEALTH = f"{URL}/healthz"
ENVIRON = {"LEDGER_URL": URL}
HELD = "the swarm's keys are not open in NATS records, whose gate says held"


def _status(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "answered", Message(), io.BytesIO(b""))


def _refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def _unchecked() -> urllib.error.URLError:
    return urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))


def _no_port() -> http.client.InvalidURL:
    return http.client.InvalidURL("nonnumeric port: 'port'")


@pytest.mark.parametrize(
    "failure",
    [
        _refused(),
        urllib.error.URLError(TimeoutError("timed out")),
        urllib.error.URLError(ssl.SSLEOFError(8, "EOF occurred in violation of protocol")),
        urllib.error.URLError(ssl.SSLZeroReturnError(6, "TLS/SSL connection has been closed (EOF)")),
        urllib.error.URLError(ssl.SSLSyscallError(5, "unexpected eof while reading")),
        TimeoutError("timed out"),
        ConnectionResetError(104, "Connection reset by peer"),
        http.client.IncompleteRead(b""),
        _status(500),
        _status(502),
        _status(503),
        urllib.error.URLError(urllib.error.URLError("WRONG_VERSION_NUMBER")),
    ],
)
def test_an_endpoint_that_does_not_answer_or_fails_itself_is_away(failure: BaseException) -> None:
    assert gate_wait.unanswered(failure) is True


@pytest.mark.parametrize(
    "failure",
    [
        _status(401),
        _status(403),
        _status(404),
        _unchecked(),
        plain_port(),
        _no_port(),
        urllib.error.URLError("unknown url type: htps"),
        ValueError("unknown url type: 'ledger/healthz'"),
    ],
)
def test_an_answer_that_waiting_cannot_change_is_not_away(failure: BaseException) -> None:
    assert gate_wait.unanswered(failure) is False


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_an_address_whose_port_is_no_number_is_not_away_as_urllib_raises_it() -> None:
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(http.client.InvalidURL) as raised:
        direct.open(f"{URL}:port/healthz", timeout=gate_wait.LEDGER_ANSWER_S)
    assert gate_wait.unanswered(raised.value) is False


def _plain_answer(plain: socket.socket) -> None:
    conn, _ = plain.accept()
    with conn:
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_tls_spoken_to_a_plain_port_is_not_away_as_urllib_raises_it() -> None:
    plain = socket.create_server(("127.0.0.1", 0))
    answering = threading.Thread(target=_plain_answer, args=(plain,))
    answering.start()
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with pytest.raises(urllib.error.URLError) as raised:
            direct.open(f"https://127.0.0.1:{plain.getsockname()[1]}/healthz", timeout=gate_wait.LEDGER_ANSWER_S)
    finally:
        plain.close()
        answering.join(gate_wait.LEDGER_ANSWER_S * 5)
    assert isinstance(raised.value.reason, ssl.SSLError)
    assert gate_wait.unanswered(raised.value) is False


def _first_step(
    monkeypatch: pytest.MonkeyPatch, records: list[BaseException], ledger: list[BaseException]
) -> tuple[list[str], list[float]]:
    asked, slept = list[str](), list[float]()

    def connect() -> str:
        asked.append("records")
        if records:
            raise records.pop(0)
        return "store"

    def urlopen(url: str, **kwargs: Any) -> Any:
        asked.append(url)
        if ledger:
            raise ledger.pop(0)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(store, "connect", connect)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=slept.append))
    return asked, slept


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_the_controllers_first_step_waits_for_the_records_and_then_for_the_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    away = [*[_refused() for _ in range(100)], _status(503)]
    asked, slept = _first_step(monkeypatch, [errors.StoreGone(HELD) for _ in range(100)], away)
    gate_wait.controller_ready(ENVIRON)
    assert (asked.count("records"), asked.count(HEALTH)) == (101, 102)
    assert asked.index(HEALTH) == 101
    assert max(slept) == gate_wait.PAUSE_CAP_S
    assert sum(slept) > 5 * redis_grace.DEFAULT_GRACE_S


@pytest.mark.feature("starters-wait-for-the-record-gate")
@pytest.mark.parametrize("refusal", [_status(401), _status(403), _status(404), _unchecked(), plain_port(), _no_port()])
def test_the_controllers_first_step_ends_at_once_on_a_ledger_answer_that_waiting_cannot_change(
    monkeypatch: pytest.MonkeyPatch, refusal: BaseException
) -> None:
    asked, slept = _first_step(monkeypatch, [], [refusal])
    with pytest.raises(SystemExit) as ended:
        gate_wait.controller_ready(ENVIRON)
    assert (asked, slept) == (["records", HEALTH], [])
    assert ended.value.code and "\n" not in str(ended.value.code)


def test_the_controllers_first_step_ends_at_once_on_a_ledger_ca_that_holds_no_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, slept = _first_step(monkeypatch, [], [])
    with pytest.raises(SystemExit) as ended:
        gate_wait.controller_ready({**ENVIRON, "LEDGER_CA_PEM": "no certificate"})
    assert (HEALTH in asked, slept) == (False, [])
    assert ended.value.code and "\n" not in str(ended.value.code)


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_the_controllers_first_step_ends_at_once_without_a_ledger_address(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, slept = _first_step(monkeypatch, [], [])
    with pytest.raises(SystemExit) as ended:
        gate_wait.controller_ready({})
    assert (asked, slept) == ([], [])
    assert "LEDGER_URL is not set" in str(ended.value.code)


def test_the_controllers_first_step_ends_with_the_old_keys_refusal_as_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = store.Unreachable("Redis is unreachable")
    refusal.__cause__ = OldKeys("the store is empty beside its old volume")
    asked, slept = _first_step(monkeypatch, [refusal], [])
    with pytest.raises(SystemExit) as ended:
        gate_wait.controller_ready(ENVIRON)
    assert (asked, slept) == (["records"], [])
    assert ended.value.code == "the store is empty beside its old volume"
