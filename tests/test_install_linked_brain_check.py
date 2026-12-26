"""The fresh session check of the installer answers no once an install drops the package of a linked brain."""

import pytest

from scripts import tool_deps
from scripts.feature_checks import install_linked_brain
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("install-keeps-linked-brain")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["install-keeps-linked-brain"] is install_linked_brain.kept
    assert install_linked_brain.kept() is True


@pytest.mark.feature("install-keeps-linked-brain")
@pytest.mark.parametrize("words", [[], ["--with-editable", "/another"]], ids=["dropped", "always another"])
def test_the_check_fails_once_an_install_names_another_set_of_packages(
    words: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_deps, "connector_packages", lambda: words)

    assert install_linked_brain.kept() is False
