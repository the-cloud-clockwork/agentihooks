"""The fresh session check that a tick started by hand for a proof swarm works on the proof's own ledger."""

from argparse import Namespace
from collections.abc import Mapping, Sequence

import pytest

from scripts import proof_own_ledger
from scripts.feature_checks import proof_tick_ledger as check
from scripts.swarm import fresh_proof, proof_tick
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit


def _as_given(environ: Mapping[str, str], files: Mapping[str, str]) -> dict[str, str]:
    return dict(environ)


def _nothing(store: RedisStore, asked: Sequence[str] | Namespace) -> None:
    return None


@pytest.mark.feature("proof-tick-own-ledger")
@pytest.mark.parametrize(
    "fault", ["", "the tick chooses no ledger", "the choice keeps the live one", "a typed command chooses no ledger"]
)
def test_the_tick_ledger_check_fails_on_each_way_back_to_the_live_ledger(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "the tick chooses no ledger":
        monkeypatch.setattr(proof_tick, "settle", _nothing)
    elif fault == "a typed command chooses no ledger":
        monkeypatch.setattr(proof_tick, "begin", _nothing)
    elif fault:
        monkeypatch.setattr(proof_own_ledger, "chosen", _as_given)
    assert check.holds() is not bool(fault)


@pytest.mark.feature("proof-tick-own-ledger")
def test_the_tick_ledger_check_is_registered_and_passes() -> None:
    assert fresh_proof._observe("proof-tick-own-ledger")  # pyright: ignore[reportPrivateUsage]
