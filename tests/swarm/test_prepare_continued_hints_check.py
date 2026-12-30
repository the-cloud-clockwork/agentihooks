from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import prepare_continued_hints
from scripts.swarm import fresh_proof, publish

pytestmark = pytest.mark.unit


@pytest.mark.feature("continued-code-prompt-uses-prepare")
def test_the_registered_check_passes() -> None:
    check = fresh_proof.CHECKS.get("prepare-continued-hints")
    assert check is not None
    assert check is prepare_continued_hints.judged
    assert check()


@pytest.mark.feature("continued-code-prompt-uses-prepare")
@pytest.mark.parametrize("source", ["handoff_envelope", "reclaim"])
def test_the_check_refuses_a_hint_source_that_is_not_retained(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    check = fresh_proof.CHECKS.get("prepare-continued-hints")
    assert check is not None
    native = publish.recorded_branch

    def recorded(repo: Path, task: dict[str, Any]) -> str:
        return "" if source in task and not task.get("branch") else native(repo, task)

    monkeypatch.setattr(publish, "recorded_branch", recorded)

    assert not check()
