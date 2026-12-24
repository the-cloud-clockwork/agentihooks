"""Runs the stats and freeze badge page test twenty times; lives only on a proof branch."""

from typing import Any

import pytest

from tests.swarm_ledger import test_summary_marks_split as badges
from tests.swarm_ledger.test_summary_marks_split import authority_live, live  # noqa: F401


@pytest.mark.browser
@pytest.mark.parametrize("turn", range(20))
def test_the_badges(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, turn: int) -> None:  # noqa: F811
    badges.test_the_page_shows_stats_and_freeze_badges_when_marks_outgrow_the_summary(live, monkeypatch)
