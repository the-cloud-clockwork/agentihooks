"""The fresh session check of the stack apply says no once a retired service stays or a tailnet front would go."""

import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import stack_retired_service
from scripts.swarm import fresh_proof, stack_init

pytestmark = pytest.mark.unit

APPLY = stack_init.apply


@pytest.mark.feature("stack-retired-service-removed")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["stack-retired-service"] is stack_retired_service.removed
    assert stack_retired_service.removed() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("stack-retired-service-removed")
@pytest.mark.parametrize("lost", ["--remove-orphans", stack_init.TAILNET])
def test_the_check_fails_once_the_apply_loses_the_removal_or_the_fronts(
    monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    def apply(home: Path, timeout: int) -> list[str]:
        return [word for word in APPLY(home, timeout) if not word.endswith(lost)]

    monkeypatch.setattr(stack_init, "apply", apply)
    assert stack_retired_service.removed() is False


@pytest.mark.feature("stack-retired-service-removed")
@pytest.mark.parametrize(
    ("name", "text"),
    [("tailnet.yaml", "    profiles: [tailnet]\n"), ("start-tailnet.sh", " --profile tailnet")],
)
def test_the_check_fails_once_the_fronts_lose_their_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, text: str
) -> None:
    bundled = tmp_path / "stack"
    shutil.copytree(stack_init.BUNDLED, bundled)
    shipped = bundled / "deploy/compose" / name
    assert text in shipped.read_text()
    shipped.write_text(shipped.read_text().replace(text, "", 1))
    monkeypatch.setattr(stack_init, "BUNDLED", bundled)
    assert stack_retired_service.removed() is False
