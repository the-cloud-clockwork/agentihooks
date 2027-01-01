"""The live check of the canary runner sees a helper that outlives a play."""

import pytest

from scripts.doctrine.canary_processes import Play
from scripts.feature_checks import canary_play_leaves_no_helper

pytestmark = pytest.mark.unit


@pytest.mark.feature("doctrine-canary")
@pytest.mark.parametrize("ends", [True, False], ids=["the runner ends the play", "the runner leaves it"])
def test_the_check_holds_only_while_the_runner_ends_what_a_play_started(
    monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    monkeypatch.setattr(canary_play_leaves_no_helper, "HELPER_S", 20)
    if not ends:
        monkeypatch.setattr(Play, "end", lambda _: [])

    assert canary_play_leaves_no_helper.holds() is ends
