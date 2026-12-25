"""A stop order that arrives during a ledger call leaves the ledger client as the exit the signal handler raised."""

from typing import Any, NoReturn

import pytest

from scripts.swarm import ledger_client
from scripts.swarm.ledger_client import LedgerClient, LedgerUnreachable
from scripts.tick import view


class StoppedLedger:
    """A ledger module double whose calls are cut short by an exit."""

    class Missing(SystemExit):
        """The ledger module's missing ledger error."""

    def __init__(self, stop: SystemExit) -> None:
        self.stop = stop

    def call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> NoReturn:
        raise self.stop

    def queue(self, slug: str, ops: list[dict[str, Any]], service: bool) -> NoReturn:
        raise self.stop


@pytest.fixture(params=[(0,), (143,), ()], ids=["zero", "number", "none"])
def stop(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> SystemExit:
    order = SystemExit(*request.param)
    monkeypatch.setattr(ledger_client, "_ledger", lambda: StoppedLedger(order))
    return order


@pytest.mark.feature("ledger-client-keeps-stop-order")
def test_a_stop_order_during_a_read_stays_the_same_exit(stop: SystemExit, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[BaseException | None] = []
    monkeypatch.setattr(view, "stopped", seen.append)
    with pytest.raises(SystemExit) as raised:
        LedgerClient().state("sw")
    assert raised.value is stop
    assert seen == []


@pytest.mark.feature("ledger-client-keeps-stop-order")
def test_a_stop_order_during_a_write_stays_the_same_exit(stop: SystemExit) -> None:
    with pytest.raises(SystemExit) as raised:
        LedgerClient().store_watchdog_copy("sw", "text", "eng-1")
    assert raised.value is stop


@pytest.mark.feature("ledger-client-keeps-stop-order")
def test_a_stop_order_while_a_write_is_queued_stays_the_same_exit(
    stop: SystemExit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ledger_client, "offline", lambda: True)
    monkeypatch.setattr(ledger_client, "slow", lambda: False)
    with pytest.raises(SystemExit) as raised:
        LedgerClient().store_watchdog_copy("sw", "text", "eng-1")
    assert raised.value is stop


@pytest.mark.feature("ledger-client-keeps-stop-order")
def test_a_full_outbox_is_still_an_unreachable_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    full = SystemExit("the local inbox outbox is full (9 of 8 bytes)")
    monkeypatch.setattr(ledger_client, "_ledger", lambda: StoppedLedger(full))
    monkeypatch.setattr(ledger_client, "offline", lambda: True)
    monkeypatch.setattr(ledger_client, "slow", lambda: False)
    with pytest.raises(LedgerUnreachable) as raised:
        LedgerClient().store_watchdog_copy("sw", "text", "eng-1")
    assert str(raised.value) == "ledger sw: the local inbox outbox is full (9 of 8 bytes)"
