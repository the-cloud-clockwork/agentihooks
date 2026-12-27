"""The live check of folder searches answers no once the hooks let a search through whole or refuse every search."""

from pathlib import Path

import pytest

from scripts.feature_checks import folder_search
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "folder-search-hides-credentials"


@pytest.mark.feature("credential-guard-folder-search")
def test_the_registered_check_sees_the_hooks_keep_a_planted_dotenv_out() -> None:
    assert fresh_proof.CHECKS[CHECK] is folder_search.hides_credentials
    assert folder_search.hides_credentials()


@pytest.mark.feature("credential-guard-folder-search")
@pytest.mark.parametrize("refusal", ["", folder_search.REFUSAL])
def test_the_registered_check_fails_once_searches_run_whole_or_are_all_refused(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        return ({}, refusal) if refusal else (given, "")

    monkeypatch.setattr(folder_search, "asked", answered)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("credential-guard-folder-search")
def test_the_registered_check_fails_once_only_the_shell_searches_run_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(place: Path, search: str) -> str:
        return folder_search.CODE + "\n" + folder_search.PLANTED

    monkeypatch.setattr(folder_search, "printed", whole)
    assert not fresh_proof.CHECKS[CHECK]()
