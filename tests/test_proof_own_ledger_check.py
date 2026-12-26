"""The fresh session check that a proof swarm's session works on its own ledger."""

from collections.abc import Mapping

import pytest

from scripts import proof_own_ledger
from scripts.feature_checks import proof_own_ledger as check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _as_given(environ: Mapping[str, str], files: Mapping[str, str]) -> dict[str, str]:
    return dict(environ)


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize("fault", ["", "no choice", "env files left in place"])
def test_the_own_ledger_check_fails_on_each_way_back_to_the_live_ledger(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "no choice":
        monkeypatch.setattr(proof_own_ledger, "chosen", _as_given)
    elif fault == "env files left in place":
        monkeypatch.setattr(proof_own_ledger, "launcher_lines", lambda environ: "")
    assert check.holds() is not bool(fault)


@pytest.mark.feature("proof-session-own-ledger")
def test_the_own_ledger_check_is_registered_and_passes() -> None:
    assert fresh_proof._observe("proof-session-own-ledger")  # pyright: ignore[reportPrivateUsage]
