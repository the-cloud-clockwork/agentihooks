import pytest

from scripts.feature_checks import support_record_found
from scripts.swarm import fresh_proof, tests_only_proof
from tests.feature_checks.test_landed_fix_checks import changed

pytestmark = pytest.mark.unit


@pytest.mark.feature("support-record-found")
@pytest.mark.parametrize(
    ("old", "new"),
    [("created=*..", "created=.."), ('run["updated_at"] > before', "False")],
    ids=["filter without a start", "late round counts"],
)
def test_the_registered_check_holds_and_fails_once_the_lookup_breaks(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    check = fresh_proof.CHECKS["support-record-found"]
    assert check is support_record_found.found
    assert check() is True
    changed(monkeypatch, tests_only_proof, "_recorded_rounds", old, new)
    assert check() is False
