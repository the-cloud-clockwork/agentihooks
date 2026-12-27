"""The live check of remote reads answers no once the hooks let one through or refuse a read of a plain file."""

from pathlib import Path

import pytest

from scripts.feature_checks import folder_search
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "remote-read-hides-credentials"


@pytest.mark.feature("credential-guard-remote-read")
def test_the_registered_check_sees_the_hooks_refuse_remote_reads() -> None:
    assert fresh_proof.CHECKS[CHECK] is folder_search.refuses_remote_reads
    assert folder_search.refuses_remote_reads()


@pytest.mark.feature("credential-guard-remote-read")
@pytest.mark.parametrize("refused", [False, True])
def test_the_registered_check_fails_once_all_reads_pass_or_all_are_refused(
    monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        return ({}, folder_search.READ_REFUSAL) if refused else (given, "")

    monkeypatch.setattr(folder_search, "asked", answered)
    assert not fresh_proof.CHECKS[CHECK]()
