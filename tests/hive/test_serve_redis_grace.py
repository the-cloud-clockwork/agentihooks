import argparse
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import cli

pytestmark = pytest.mark.unit

REFUSED = "Error 111 connecting to agentihooks-swarm-redis-tls:6379. Connection refused."


class _Server:
    server_address = ("0.0.0.0", 8770)

    def __init__(self) -> None:
        self.served = 0

    def serve_forever(self) -> None:
        self.served += 1


def _args() -> argparse.Namespace:
    return argparse.Namespace(tls_cert=None, tls_key=None, host="127.0.0.1", port=8770)


def _world(monkeypatch: pytest.MonkeyPatch, refusals: int) -> tuple[list[float], _Server]:
    from scripts.storage import errors
    from scripts.swarm import gate_wait, redis_grace

    monkeypatch.delenv(redis_grace.GRACE_ENV, raising=False)
    now, slept, asked, made = [0.0], [], [0], _Server()

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    def client() -> Any:
        asked[0] += 1
        if asked[0] <= refusals:
            raise errors.StoreGone(REFUSED)
        return "redis"

    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    monkeypatch.setattr(cli, "redis_client", client)
    monkeypatch.setattr(cli.auth, "settle_masters", lambda redis, environ: None)
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(cli.server, "make_server", lambda *args, **kwargs: made)
    return slept, made


@pytest.mark.feature("controller-lead-rides-out-redis-restart")
def test_hive_serve_rides_out_redis_refusing_its_start_inside_the_grace_window(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept, made = _world(monkeypatch, refusals=3)
    assert cli._serve(_args()) == 0
    assert (slept, made.served) == ([1.0, 2.0, 4.0], 1)
    said = capsys.readouterr().err.splitlines()
    assert [line.startswith("hive serve: ") and line.endswith(REFUSED) for line in said[:3]] == [True] * 3


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_hive_serve_waits_for_as_long_as_the_records_stay_away(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import gate_wait, redis_grace

    slept, made = _world(monkeypatch, refusals=200)
    assert cli._serve(_args()) == 0
    assert max(slept) == gate_wait.PAUSE_CAP_S
    assert sum(slept) > 5 * redis_grace.DEFAULT_GRACE_S
    assert made.served == 1


def test_hive_serve_ends_at_once_on_a_refused_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.storage import errors

    slept, made = _world(monkeypatch, refusals=0)
    monkeypatch.setattr(
        cli, "redis_client", lambda: (_ for _ in ()).throw(errors.LoginRefused("the login was refused"))
    )
    with pytest.raises(errors.LoginRefused):
        cli._serve(_args())
    assert (slept, made.served) == ([], 0)
