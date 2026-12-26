"""What the live check of a swarm without Redis asks and says, against records in memory."""

import pytest

from scripts.feature_checks import swarm_without_redis as check
from tests.store_double import StoreServer

pytestmark = pytest.mark.unit


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> StoreServer:
    made = StoreServer()
    monkeypatch.setattr(check, "open_records", made.records)
    return made


@pytest.mark.feature("swarm-without-redis")
def test_the_keys_are_read_from_nats_with_no_redis(capsys: pytest.CaptureFixture[str], server: StoreServer) -> None:
    assert check.main() == 0
    assert capsys.readouterr().out == "the swarm's keys are read from NATS with no Redis\n"


@pytest.mark.feature("swarm-without-redis")
def test_a_store_that_cannot_be_read_is_named_and_fails(
    capsys: pytest.CaptureFixture[str], server: StoreServer
) -> None:
    server.connected = False

    assert check.main() == 1
    assert capsys.readouterr().out.startswith("the swarm's keys cannot be read from NATS: ")
