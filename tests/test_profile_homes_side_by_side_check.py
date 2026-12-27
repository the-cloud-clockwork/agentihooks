"""The fresh session check that two renders of one profile at the same moment both end well."""

import pytest

from scripts.feature_checks import profile_homes_side_by_side
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "profile-homes-side-by-side"
BREAKS = {
    "a render fails on a vanished home": "def _held(home, live):\n    raise FileNotFoundError(home)\nhomes._held = _held",
    "the old homes stay": "homes._remove = lambda home: None",
    "a home in use goes": "homes.live_homes = lambda: []",
}


@pytest.mark.feature("profile-homes-side-by-side")
def test_the_registered_check_sees_two_renders_end_well() -> None:
    assert fresh_proof.CHECKS[CHECK] is profile_homes_side_by_side.both_end_well
    assert profile_homes_side_by_side.both_end_well()


@pytest.mark.feature("profile-homes-side-by-side")
@pytest.mark.parametrize("broken", BREAKS.values(), ids=BREAKS.keys())
def test_the_registered_check_fails_once_the_cleanup_breaks(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    play = f"from scripts.profiles import homes\n{broken}\n{profile_homes_side_by_side.PLAY}"
    monkeypatch.setattr(profile_homes_side_by_side, "PLAY", play)
    assert not fresh_proof.CHECKS[CHECK]()
