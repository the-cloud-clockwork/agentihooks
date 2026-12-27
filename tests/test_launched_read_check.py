"""The live check of launched reads answers no once the hooks let one through or refuse a read of a sample file."""

from pathlib import Path

import pytest

from scripts.feature_checks import folder_search
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "launched-read-hides-credentials"


@pytest.mark.feature("credential-guard-launched-read")
def test_the_registered_check_sees_the_hooks_refuse_launched_reads() -> None:
    assert fresh_proof.CHECKS[CHECK] is folder_search.refuses_launched_reads
    assert folder_search.refuses_launched_reads()


@pytest.mark.feature("credential-guard-launched-read")
@pytest.mark.parametrize("refused", [False, True])
def test_the_registered_check_fails_once_all_forms_pass_or_all_are_refused(
    monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        return ({}, folder_search.LAUNCHED_REFUSAL) if refused else (given, "")

    monkeypatch.setattr(folder_search, "asked", answered)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("credential-guard-launched-read")
def test_the_check_plants_the_dotenv_it_asks_about(monkeypatch: pytest.MonkeyPatch) -> None:
    planted: list[bool] = []

    def answered(place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        planted.append(folder_search.PLANTED in (place / ".env").read_text(encoding="utf-8"))
        return given, ""

    monkeypatch.setattr(folder_search, "asked", answered)
    folder_search.refuses_launched_reads()
    assert planted and all(planted)
