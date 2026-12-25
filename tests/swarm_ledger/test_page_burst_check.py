"""The fresh session check of the ledger page answers no on a page script that keeps the parts it read before a burst."""

import pytest

from scripts.feature_checks import page_burst_load
from scripts.swarm import fresh_proof, lab_start_check

pytestmark = pytest.mark.unit
REPAIR = 'if (older.length || newest > heldRev) refreshSummary(["meta", ...older]);'
BEFORE = 'if (newest > heldRev) refreshSummary(["meta"]);'


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_registered_check_passes_on_the_installed_page() -> None:
    assert fresh_proof.CHECKS["page-burst-during-load"] is page_burst_load.read_again
    assert page_burst_load.read_again() is True


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_check_fails_on_a_page_that_reads_the_metadata_alone() -> None:
    script = (page_burst_load.MODULES / "seed.js").read_text(encoding="utf-8")
    assert script.count(REPAIR) == 1
    assert page_burst_load.shown(script.replace(REPAIR, BEFORE)) == ["old"]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_check_shows_nothing_for_a_script_that_does_not_load() -> None:
    assert page_burst_load.shown("export const seed = ;") == []


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_a_machine_without_node_says_it_cannot_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(lab_start_check.CannotTell, match="no node"):
        page_burst_load.read_again()
