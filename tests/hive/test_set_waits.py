import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import cli, registry
from scripts.storage import errors
from scripts.swarm import gate_wait, redis_grace
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

AWAY = "the swarm's records did not answer"
STARTED = ["--keep", "--reason", "the worker started", "worker-member", "max-agents=3"]


def _slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept = list[float]()
    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=slept.append))
    return slept


def _records(monkeypatch: pytest.MonkeyPatch, refusals: list[BaseException]) -> tuple[StoreDouble, list[int]]:
    store, asked = StoreDouble(), list[int]()

    def client() -> StoreDouble:
        asked.append(1)
        if len(asked) <= len(refusals):
            raise refusals[len(asked) - 1]
        return store

    monkeypatch.setattr(cli, "redis_client", client)
    return store, asked


@pytest.mark.feature("worker-start-waits-to-register")
def test_a_set_told_to_wait_asks_again_while_the_records_are_away_and_then_writes_the_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _slept(monkeypatch)
    store, asked = _records(monkeypatch, [errors.StoreGone(AWAY)] * 200)

    assert cli.main(["set", "--wait", *STARTED]) == 0

    assert len(asked) == 201
    assert max(slept) == gate_wait.PAUSE_CAP_S
    assert sum(slept) > 5 * redis_grace.DEFAULT_GRACE_S
    said = capsys.readouterr()
    assert json.loads(said.out)["max_agents"] == 3
    assert (registry.show(store, "worker-member") or {})["max_agents"] == 3
    assert said.err.splitlines()[0].startswith("hive set: ")


@pytest.mark.feature("worker-start-waits-to-register")
def test_a_set_told_to_wait_asks_again_when_the_records_do_not_take_the_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _slept(monkeypatch)
    store, _ = _records(monkeypatch, [])
    write, tried = registry.update, list[int]()

    def update(*args: Any, **kwargs: Any) -> dict[str, Any]:
        tried.append(1)
        if len(tried) == 1:
            raise errors.StoreSilent(AWAY)
        return write(*args, **kwargs)

    monkeypatch.setattr(registry, "update", update)

    assert cli.main(["set", "--wait", *STARTED]) == 0

    assert (len(tried), slept) == (2, [gate_wait.PAUSE_S])
    assert (registry.show(store, "worker-member") or {})["max_agents"] == 3
    assert json.loads(capsys.readouterr().out)["max_agents"] == 3


def test_a_set_told_to_wait_still_ends_at_once_on_a_refused_login(monkeypatch: pytest.MonkeyPatch) -> None:
    slept = _slept(monkeypatch)
    _, asked = _records(monkeypatch, [errors.LoginRefused("the servers refused the login")])

    with pytest.raises(errors.LoginRefused):
        cli.main(["set", "--wait", *STARTED])

    assert (len(asked), slept) == (1, [])


def test_a_set_not_told_to_wait_ends_when_the_records_are_away(monkeypatch: pytest.MonkeyPatch) -> None:
    slept = _slept(monkeypatch)
    _, asked = _records(monkeypatch, [errors.StoreGone(AWAY)])

    with pytest.raises(errors.StoreGone):
        cli.main(["set", *STARTED])

    assert (len(asked), slept) == (1, [])
