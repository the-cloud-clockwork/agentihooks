"""The fresh session check that a proof swarm's session opens its own store."""

from collections.abc import Mapping

import pytest

from scripts import runtime_env
from scripts.feature_checks import proof_own_store as check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _nothing(environ: Mapping[str, str]) -> dict[str, str]:
    return {}


@pytest.mark.feature("proof-session-own-store")
@pytest.mark.parametrize("fault", ["", "nothing pinned", "live store filled"])
def test_the_own_store_check_fails_on_each_way_back_to_the_live_store(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "nothing pinned":
        monkeypatch.setattr(runtime_env, "proof_store", _nothing)
    elif fault == "live store filled":
        monkeypatch.setattr(runtime_env, "proof_names", lambda environ: frozenset[str]())
    assert check.holds() is not bool(fault)


@pytest.mark.feature("proof-session-own-store")
def test_the_own_store_check_is_registered_and_passes() -> None:
    assert fresh_proof._observe("proof-session-own-store")  # pyright: ignore[reportPrivateUsage]
