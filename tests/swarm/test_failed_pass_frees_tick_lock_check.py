from contextlib import nullcontext

import pytest

from scripts.feature_checks import failed_pass_frees_tick_lock
from scripts.swarm import controller, fresh_proof

pytestmark = pytest.mark.unit

CHECK = "failed-pass-frees-tick-lock"


@pytest.mark.feature("swarm-tick-lock")
def test_the_fresh_check_of_the_tick_lock_passes_and_leaves_no_lock_behind() -> None:
    live = set(controller._LIVE)
    assert fresh_proof.CHECKS[CHECK] is failed_pass_frees_tick_lock.freed
    assert fresh_proof.CHECKS[CHECK]() is True
    assert live == controller._LIVE


@pytest.mark.parametrize(("name", "broken"), [("_given_back", lambda *_: nullcontext()), ("_dead", lambda _raw: True)])
@pytest.mark.feature("swarm-tick-lock")
def test_the_fresh_check_of_the_tick_lock_sees_a_kept_and_a_stolen_lock(
    name: str, broken: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller, "_LIVE", set[str]())
    monkeypatch.setattr(controller, name, broken)
    assert fresh_proof.CHECKS[CHECK]() is False
