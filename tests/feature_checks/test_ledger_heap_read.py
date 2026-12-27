import tracemalloc
from collections.abc import Mapping

import pytest

from scripts.feature_checks import ledger_heap_read
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import heap_snapshot, ledger_server


@pytest.mark.feature("ledger-heap-snapshot")
def test_the_registered_check_holds_on_the_read_as_it_is() -> None:
    assert fresh_proof.CHECKS["ledger-heap-read"] is ledger_heap_read.holds
    assert ledger_heap_read.holds()
    assert ledger_heap_read.probe()


@pytest.mark.feature("ledger-heap-snapshot")
@pytest.mark.parametrize("always", [True, False], ids=["traced without the setting", "never traced"])
def test_the_check_fails_once_the_setting_no_longer_decides(monkeypatch: pytest.MonkeyPatch, always: bool) -> None:
    def started(environ: Mapping[str, str]) -> None:
        if always:
            tracemalloc.start()

    monkeypatch.setattr(heap_snapshot, "start", started)
    assert not ledger_heap_read.probe()


@pytest.mark.feature("ledger-heap-snapshot")
def test_the_check_fails_once_the_read_needs_no_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def operator(*_: object) -> str:
        return ""

    monkeypatch.setattr(ledger_server.authority, "caller", operator)
    assert not ledger_heap_read.probe()
