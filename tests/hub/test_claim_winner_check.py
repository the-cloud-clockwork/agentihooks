from typing import Any

import pytest

from scripts.feature_checks import claim_winner
from scripts.hub.admission import Admission
from scripts.inbox.record_step import Moved
from scripts.swarm.naming import build


@pytest.mark.feature("hub-claim-one-write")
def test_fresh_check_keeps_the_winner_of_the_installed_claim() -> None:
    assert claim_winner.survives()


@pytest.mark.feature("hub-claim-one-write")
def test_fresh_check_refuses_cleanup_of_an_aborted_tentative_name(monkeypatch: pytest.MonkeyPatch) -> None:
    claim = Admission._claim

    def broken(self: Admission, *args: Any, **kwargs: Any) -> Any:
        try:
            return claim(self, *args, **kwargs)
        except Moved:
            self._unclaim(claim_winner.SLUG, "task", build("engineer", "a1b2c3", 1))
            raise

    monkeypatch.setattr(Admission, "_claim", broken)
    assert not claim_winner.survives()
