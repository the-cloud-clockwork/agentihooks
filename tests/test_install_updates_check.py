"""The fresh session check of the installer answers no once a reinstall names no package or names an unchanged one."""

import pytest

from scripts import tool_deps
from scripts.feature_checks import install_updates
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("install-names-updated-packages")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["install-names-updated-packages"] is install_updates.named
    assert install_updates.named() is True


@pytest.mark.feature("install-names-updated-packages")
@pytest.mark.parametrize("lines", [[], ["Updated probe 1.0 -> 2.0"]], ids=["names none", "names one at each install"])
def test_the_check_fails_once_an_install_names_other_packages(
    lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_deps, "updated", lambda _before: lines)

    assert install_updates.named() is False
