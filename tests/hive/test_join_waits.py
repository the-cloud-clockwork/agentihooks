import http.client
import io
import ssl
import urllib.error
from collections.abc import Iterator
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import auth, cli
from scripts.swarm import gate_wait, redis_grace

pytestmark = pytest.mark.unit

URL = "https://hub.example.test"
GRANT = {"id": "fixture-member", "nats_credentials": "fixture nats credentials\n", "bus_scoped": True}


@pytest.fixture
def invite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "joined"))
    path = tmp_path / "invite"
    path.write_text(auth.env_text(URL, {"id": "fixture-member", "ledger_credential": "fixture-invite"}))
    return path


def _plain_port() -> urllib.error.URLError:
    refused = ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1010)")
    refused.reason = "WRONG_VERSION_NUMBER"
    return urllib.error.URLError(refused)


def _slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept = list[float]()
    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=slept.append))
    return slept


def _endpoint(monkeypatch: pytest.MonkeyPatch, refusals: list[BaseException]) -> list[int]:
    asked = list[int]()

    def post(url: str, path: str, body: dict[str, Any], action: str, environ: Any) -> dict[str, Any]:
        asked.append(1)
        if len(asked) <= len(refusals):
            raise refusals[len(asked) - 1]
        return dict(GRANT)

    monkeypatch.setattr(cli, "_post", post)
    return asked


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_a_join_told_to_wait_asks_again_while_the_hive_endpoint_is_away(
    invite: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _slept(monkeypatch)
    asked = _endpoint(monkeypatch, [auth.HiveAway(f"the hive at {URL} is unreachable (refused)")] * 200)
    assert cli.main(["join", "--wait", str(invite)]) == 0
    assert len(asked) == 201
    assert max(slept) == gate_wait.PAUSE_CAP_S
    assert sum(slept) > 5 * redis_grace.DEFAULT_GRACE_S
    said = capsys.readouterr()
    assert said.out.startswith("joined hive member fixture-member")
    assert said.err.splitlines()[0].startswith("hive join: ")


def test_a_join_told_to_wait_still_ends_on_a_refusal_of_the_hive(
    invite: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _slept(monkeypatch)
    asked = _endpoint(monkeypatch, [auth.HiveError("the ledger credential is not a member's")])
    assert cli.main(["join", "--wait", str(invite)]) == 1
    assert (len(asked), slept) == (1, [])
    assert "hive join refused: the ledger credential is not a member's" in capsys.readouterr().err


def test_a_join_not_told_to_wait_ends_when_the_hive_endpoint_is_away(
    invite: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _slept(monkeypatch)
    asked = _endpoint(monkeypatch, [auth.HiveAway(f"the hive at {URL} is unreachable (refused)")])
    assert cli.main(["join", str(invite)]) == 1
    assert (len(asked), slept) == (1, [])
    assert "hive join refused: the hive at https://hub.example.test is unreachable" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("failure", "away"),
    [
        (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), True),
        (TimeoutError("timed out"), True),
        (
            urllib.error.HTTPError(
                URL, 503, "stalled", Message(), io.BytesIO(b'{"error": "the hive store did not answer"}')
            ),
            True,
        ),
        (urllib.error.HTTPError(URL, 502, "bad gateway", Message(), io.BytesIO(b"<html>")), True),
        (urllib.error.HTTPError(URL, 403, "forbidden", Message(), io.BytesIO(b'{"error": "not a member"}')), False),
    ],
)
def test_the_hive_endpoint_is_away_when_it_does_not_answer_or_its_store_does_not(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException, away: bool
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise failure

    monkeypatch.setattr(cli.urllib.request, "urlopen", refuse)
    with pytest.raises(auth.HiveError) as raised:
        cli._post(URL, "/hive/refresh", {}, "join", {})
    assert isinstance(raised.value, auth.HiveAway) is away


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")),
        _plain_port(),
        http.client.InvalidURL("nonnumeric port: 'port'"),
        urllib.error.URLError("unknown url type: htps"),
    ],
)
def test_a_hive_endpoint_that_waiting_cannot_change_is_refused_and_not_away(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise failure

    monkeypatch.setattr(cli.urllib.request, "urlopen", refuse)
    with pytest.raises(auth.HiveError) as raised:
        cli._post(URL, "/hive/refresh", {}, "join", {})
    assert not isinstance(raised.value, auth.HiveAway)


@pytest.mark.parametrize("failure", [PermissionError(13, "Permission denied"), ssl.SSLError("no certificate")])
def test_a_ledger_ca_that_cannot_be_read_is_refused_and_not_a_hive_that_is_away(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    def unreadable(environ: Any) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(cli, "_trust", unreadable)
    monkeypatch.setattr(cli.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("posted"))
    with pytest.raises(auth.HiveError) as raised:
        cli._post(URL, "/hive/refresh", {}, "join", {})
    assert not isinstance(raised.value, auth.HiveAway)
    assert "ledger CA" in str(raised.value)


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_a_join_told_to_wait_gives_the_refresh_lock_back_between_its_tries(
    invite: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = list[str]()

    @contextmanager
    def lock(environ: Any) -> Iterator[None]:
        seen.append("taken")
        try:
            yield
        finally:
            seen.append("given back")

    monkeypatch.setattr(cli, "refresh_lock", lock)
    monkeypatch.setattr(
        gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda seconds: seen.append("slept"))
    )
    _endpoint(monkeypatch, [auth.HiveAway(f"the hive at {URL} is unreachable (refused)")] * 2)
    assert cli.main(["join", "--wait", str(invite)]) == 0
    assert seen == ["taken", "given back", "slept"] * 2 + ["taken", "given back"]
