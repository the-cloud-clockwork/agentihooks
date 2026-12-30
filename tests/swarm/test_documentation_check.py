"""The live check of a commit beside text fails once the text is passed over and once every commit in it counts."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import documentation_commit
from scripts.swarm import done_gate, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("documentation-evidence-from-own-source")
@pytest.mark.parametrize("own", [lambda task, link: False, lambda task, link: True], ids=["no commit", "every commit"])
def test_the_live_check_fails_once_no_commit_or_every_commit_beside_text_counts(
    monkeypatch: pytest.MonkeyPatch, own: Callable[[dict[str, Any], str], bool]
) -> None:
    assert fresh_proof.CHECKS["documentation-commit-beside-text"] is documentation_commit.beside_text
    assert documentation_commit.beside_text()
    monkeypatch.setattr(done_gate, "own_commit", own)
    assert not documentation_commit.beside_text()
