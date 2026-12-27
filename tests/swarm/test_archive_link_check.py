import pytest

from hooks.context import read_only_shell
from profiles.package.roles._guards import no_code_edits
from scripts.feature_checks import archive_outside_link
from scripts.swarm import fresh_proof


@pytest.mark.feature("read-only-roles-refuse-archive-extraction-through-outside-links")
def test_the_archive_link_check_passes_the_installed_guard() -> None:
    check = fresh_proof.CHECKS["archive-outside-link"]
    assert check is archive_outside_link.refused
    assert check()


@pytest.mark.feature("read-only-roles-refuse-archive-extraction-through-outside-links")
@pytest.mark.parametrize("reason", ["", "refused"])
def test_the_archive_link_check_rejects_an_indiscriminate_guard(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    monkeypatch.setattr(no_code_edits, "deny_reason", lambda payload, role, home: reason)
    assert not fresh_proof.CHECKS["archive-outside-link"]()


@pytest.mark.feature("read-only-roles-refuse-archive-extraction-through-outside-links")
def test_the_archive_link_check_rejects_missing_destination_traversal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read_only_shell, "_extraction_within", lambda *args: True)
    assert not fresh_proof.CHECKS["archive-outside-link"]()
