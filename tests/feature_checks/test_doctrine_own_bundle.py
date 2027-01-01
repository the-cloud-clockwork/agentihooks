"""The fresh session check that a bundle of its own passes the doctrine command and one real fault in it does not."""

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.feature("doctrine-document-coverage")
def test_the_registered_check_passes_a_bundle_without_ci_entries_in_a_new_process() -> None:
    from scripts.feature_checks import doctrine_own_bundle
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["doctrine-own-bundle"] is doctrine_own_bundle.read
    assert doctrine_own_bundle.read() is True


@pytest.mark.feature("doctrine-document-coverage")
@pytest.mark.parametrize(("name", "value"), [("CLEAN", "ci.99"), ("STALE", "shared/security")])
def test_the_check_fails_once_the_clean_bundle_is_refused_or_the_stale_entry_passes(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    from scripts.feature_checks import doctrine_own_bundle

    monkeypatch.setattr(doctrine_own_bundle, name, value)
    assert doctrine_own_bundle.read() is False
