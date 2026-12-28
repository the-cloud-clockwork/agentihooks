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


@pytest.mark.feature("credential-guard-folder-search")
def test_the_registered_check_fails_once_shell_searches_leave_only_the_dotenv_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def without_dotenv(place: Path, _search: str) -> str:
        return "".join(path.read_text(encoding="utf-8") for path in place.iterdir() if path.name != ".env")

    monkeypatch.setattr(folder_search, "printed", without_dotenv)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("credential-guard-folder-search")
@pytest.mark.parametrize(
    ("names", "shown", "passes"),
    [
        (".env,.env.*", folder_search.CODE, False),
        (".env,.bashrc", "", False),
        (".env,.bashrc", folder_search.CODE, True),
    ],
)
def test_the_registered_check_asks_for_the_code_line_and_the_startup_file_in_the_grep_tool(
    monkeypatch: pytest.MonkeyPatch, names: str, shown: str, passes: bool
) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], mode: str) -> tuple[dict[str, str], str]:
        return ({**given, "glob": f"!{{{names}}}"}, "") if mode == "bypassPermissions" else ({}, folder_search.REFUSAL)

    monkeypatch.setattr(folder_search, "asked", answered)
    monkeypatch.setattr(folder_search, "printed", lambda _place, _search: shown)
    assert fresh_proof.CHECKS[CHECK]() is passes
