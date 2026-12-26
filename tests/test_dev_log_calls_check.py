"""The fresh session check of the dev log says no once git is asked per commit or a note is lost."""

from pathlib import Path

import pytest

from scripts import dev_changelog
from scripts.feature_checks import dev_log_calls
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-log-page")
def test_the_registered_check_passes_on_the_dev_log_as_it_is() -> None:
    assert fresh_proof.CHECKS["dev-log-few-git-calls"] is dev_log_calls.few
    assert dev_log_calls.few() is True


@pytest.mark.feature("dev-log-page")
def test_the_check_fails_once_git_is_asked_per_note(monkeypatch: pytest.MonkeyPatch) -> None:
    batch = dev_changelog.note_texts

    def one_by_one(repo: Path, blobs: list[str]) -> dict[str, str]:
        return {blob: batch(repo, [blob])[blob] for blob in blobs}

    monkeypatch.setattr(dev_changelog, "note_texts", one_by_one)
    assert dev_log_calls.few() is False


@pytest.mark.feature("dev-log-page")
@pytest.mark.parametrize(("reader", "nothing"), [("added_fragments", {}), ("releases", [])])
def test_the_check_fails_once_the_notes_or_the_releases_are_lost(
    monkeypatch: pytest.MonkeyPatch, reader: str, nothing: object
) -> None:
    monkeypatch.setattr(dev_changelog, reader, lambda *_: nothing)
    assert dev_log_calls.few() is False
