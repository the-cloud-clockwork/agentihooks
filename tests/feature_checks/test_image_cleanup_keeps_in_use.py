from datetime import timedelta
from pathlib import Path

import pytest

from scripts import ci_image_cleanup as cleanup
from scripts.feature_checks import image_cleanup_keeps_in_use
from scripts.swarm import fresh_proof


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_the_registered_check_holds_on_the_rule_as_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["image-cleanup-keeps-in-use"] is image_cleanup_keeps_in_use.holds
    assert image_cleanup_keeps_in_use.holds()
    assert capsys.readouterr().out == ""


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("days", [14, 47])
def test_the_check_fails_once_hive_images_stay_another_time(monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    monkeypatch.setattr(cleanup, "KEEP_LONGER", {image_cleanup_keeps_in_use.PACKAGE: timedelta(days=days)})
    assert not image_cleanup_keeps_in_use.holds()


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_the_check_fails_once_a_pinned_image_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(_: Path) -> set[str]:
        return set()

    monkeypatch.setattr(cleanup, "written", nothing)
    assert not image_cleanup_keeps_in_use.holds()


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_the_check_fails_once_a_run_deletes_more_than_its_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    real = cleanup.delete

    def unlimited(packages: cleanup.Packages, reports: list[cleanup.Report], budget: int) -> tuple[int, int]:
        return real(packages, reports, budget + 1)

    monkeypatch.setattr(cleanup, "delete", unlimited)
    assert not image_cleanup_keeps_in_use.holds()
