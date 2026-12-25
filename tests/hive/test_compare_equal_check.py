"""The live check of hive compare answers no once a name of one side counts or a needed name is accepted."""

import pytest

from scripts.feature_checks import hive_compare_equal
from scripts.hive import config, setup
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "hive-compare-equal"


@pytest.mark.feature("hive-compare-host-tables")
def test_the_registered_check_reads_an_equal_hive_and_a_missing_needed_name() -> None:
    assert fresh_proof.CHECKS[CHECK] is hive_compare_equal.tells_needed_name
    assert hive_compare_equal.tells_needed_name()


@pytest.mark.feature("hive-compare-host-tables")
@pytest.mark.parametrize(
    ("table", "changed"),
    [
        ((setup, "HOST_ONLY"), {}),
        ((config, "HIVE_ONLY"), {}),
        ((setup, "HOST_ONLY"), {**setup.HOST_ONLY, hive_compare_equal.NEEDED: "accepted by mistake"}),
    ],
    ids=["workstation name counts", "hive name counts", "needed name accepted"],
)
def test_the_registered_check_fails_once_a_table_changes_the_answer(
    monkeypatch: pytest.MonkeyPatch, table: tuple[object, str], changed: dict[str, str]
) -> None:
    monkeypatch.setattr(*table, changed)
    assert not fresh_proof.CHECKS[CHECK]()
