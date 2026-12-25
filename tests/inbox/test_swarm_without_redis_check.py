"""What the live check of a swarm without Redis asks and says, with a stand in for the store."""

from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import swarm_without_redis as check
from scripts.storage import redis_backend

pytestmark = pytest.mark.unit


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Mock:
    made = Mock()
    monkeypatch.setattr(check, "StoreClient", made)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records")
    return made


@pytest.mark.feature("swarm-without-redis")
@pytest.mark.parametrize("setting", [None, "redis"])
def test_a_host_without_the_records_passes_and_opens_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], store: Mock, setting: str | None
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM_STORE")
    if setting:
        monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", setting)
    assert check.main() == 0
    assert capsys.readouterr().out == "this host has the records switched off, so its swarm still uses Redis\n"
    store.assert_not_called()


@pytest.mark.feature("swarm-without-redis")
@pytest.mark.parametrize(
    ("answers", "printed"),
    [
        (None, "the swarm's keys are in Redis, so the swarm still needs one\n"),
        (True, "the swarm's keys are read from NATS with no Redis\n"),
    ],
)
def test_the_keys_are_read_past_a_redis_that_is_nowhere_once_nats_holds_them(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    store: Mock,
    answers: bool | None,
    printed: str,
) -> None:
    library: Any = Mock()
    monkeypatch.setattr(redis_backend, "redis", library)
    store.return_value.answers.return_value = answers
    assert check.main() == 0
    assert capsys.readouterr().out == printed
    library.Redis.from_url.assert_called_once_with("redis://127.0.0.1:1/0")
    store.assert_called_once_with(library.Redis.from_url.return_value, check.open_records)
    asked = [call.args for call in store.return_value.exists.call_args_list]
    assert asked == ([(f"{check.ROOT}:swarms",)] if answers else [])
