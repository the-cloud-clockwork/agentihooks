"""The fresh session check of the Hives panel answers no on a panel that names the pods of a hive out of order."""

import pytest

from scripts.feature_checks import hive_pod_order
from scripts.swarm import fresh_proof, lab_start_check

pytestmark = pytest.mark.unit
SORTED = ".sort((a, b) => (a < b ? -1 : 1))"


@pytest.mark.feature("hive-pod-parts")
def test_the_registered_check_passes_on_the_installed_panel() -> None:
    assert fresh_proof.CHECKS["hive-pod-order"] is hive_pod_order.in_order
    assert hive_pod_order.in_order() is True


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize("fault", ["", ".sort((a, b) => (a < b ? 1 : -1))"], ids=["unsorted", "backwards"])
def test_the_check_fails_on_a_panel_that_names_the_pods_out_of_order(fault: str) -> None:
    script = hive_pod_order.SCRIPT.read_text(encoding="utf-8")
    assert script.count(SORTED) == 1
    assert hive_pod_order.shown(script.replace(SORTED, fault)) == ["pod-1 · pod-0"]


@pytest.mark.feature("hive-pod-parts")
def test_the_check_shows_nothing_for_a_panel_that_does_not_load() -> None:
    assert hive_pod_order.shown("export const renderHives = ;") == []


@pytest.mark.feature("hive-pod-parts")
def test_a_machine_without_node_says_it_cannot_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(lab_start_check.CannotTell, match="no node"):
        hive_pod_order.in_order()
