"""The fresh session check that the reload notice of a home below a long path stays short and whole."""

from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import rules_refresh
from scripts.feature_checks import reload_notice_long_home
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("profile-reload-notice")
def test_the_registered_check_passes_on_a_long_home() -> None:
    assert fresh_proof.CHECKS["reload-notice-long-home"] is reload_notice_long_home.holds
    assert reload_notice_long_home.holds() is True


@pytest.mark.feature("profile-reload-notice")
@pytest.mark.parametrize(
    "broken",
    [
        lambda notice, home: notice + str(home) * 3,
        lambda notice, home: notice.replace(str(home), home.name),
        lambda notice, _: notice.replace("Read CLAUDE.md of that home again", ""),
        lambda notice, _: notice.replace("read resource doctrine://<id>", ""),
        lambda notice, _: notice.replace("read resource doctrine://index", ""),
    ],
    ids=["path named again", "path cut", "no instruction file", "no read command", "no list command"],
)
def test_the_check_fails_once_the_notice_grows_or_loses_a_part(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, broken: Callable[[str, Path], str]
) -> None:
    whole = rules_refresh.reload_notice
    assert reload_notice_long_home.played(tmp_path / "whole") is True
    monkeypatch.setattr(rules_refresh, "reload_notice", lambda home: broken(whole(home), home))
    assert reload_notice_long_home.played(tmp_path / "broken") is False
