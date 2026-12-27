"""The live check of remote searches answers no once the hooks let one through or refuse the form they show."""

from pathlib import Path

import pytest

from scripts.feature_checks import folder_search
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "remote-search-hides-credentials"


@pytest.mark.feature("credential-guard-remote-search")
def test_the_registered_check_sees_the_hooks_refuse_remote_searches() -> None:
    assert fresh_proof.CHECKS[CHECK] is folder_search.refuses_remote_searches
    assert folder_search.refuses_remote_searches()


@pytest.mark.feature("credential-guard-remote-search")
@pytest.mark.parametrize("refusal", ["", folder_search.REMOTE_REFUSAL])
def test_the_registered_check_fails_once_all_searches_pass_or_all_are_refused(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        return ({}, refusal) if refusal else (given, "")

    monkeypatch.setattr(folder_search, "asked", answered)
    assert not fresh_proof.CHECKS[CHECK]()
