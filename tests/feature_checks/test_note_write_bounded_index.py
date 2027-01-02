import pytest


@pytest.mark.feature("note-write-bounded-index")
def test_the_registered_check_proves_bounded_writes_and_complete_filling() -> None:
    from scripts.swarm.fresh_proof import CHECKS

    assert CHECKS["note-write-bounded-index"]()


@pytest.mark.feature("note-write-bounded-index")
def test_the_check_refuses_an_unbounded_foreground_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.note_write_bounded_index import holds
    from scripts.instruction_register import swarm

    monkeypatch.setattr(swarm, "NOTE_BACKFILL_LIMIT", 100)
    assert not holds()
