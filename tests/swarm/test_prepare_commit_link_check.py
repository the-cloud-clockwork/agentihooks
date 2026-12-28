import re

import pytest

from scripts.feature_checks import prepare_commit_link
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_kinds

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepare-landed-branch-gone")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["prepare-commit-link"]()


@pytest.mark.feature("prepare-landed-branch-gone")
@pytest.mark.parametrize("links", ["no link", ".*"], ids=["every-link-skips-the-look", "no-link-skips-the-look"])
def test_the_registered_check_rejects_a_broken_reading_of_the_link(monkeypatch: pytest.MonkeyPatch, links: str) -> None:
    monkeypatch.setattr(ledger_kinds, "COMMIT_LINK", re.compile(links))

    assert not prepare_commit_link.judged()
