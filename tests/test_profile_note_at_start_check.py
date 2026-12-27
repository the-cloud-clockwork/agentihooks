"""The fresh session check that a session hears of a profile refresh only when the text changed since its start."""

from pathlib import Path

import pytest

from hooks.context import rules_refresh
from scripts.feature_checks import profile_note_at_start
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("profile-reload-notice")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["profile-note-at-start"] is profile_note_at_start.holds
    assert profile_note_at_start.holds() is True


@pytest.mark.feature("profile-reload-notice")
@pytest.mark.parametrize(
    ("name", "broken", "expected"),
    [
        ("started", None, True),
        ("started", lambda *_: None, False),
        ("maybe_inject", lambda *_: None, False),
        ("_knows", lambda *_: False, False),
    ],
    ids=["whole", "no note at the start", "no notice", "note not read"],
)
def test_the_check_fails_once_the_note_or_the_notice_breaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, broken: object, expected: bool
) -> None:
    if broken is not None:
        monkeypatch.setattr(rules_refresh, name, broken)
    assert profile_note_at_start.played(tmp_path) is expected
