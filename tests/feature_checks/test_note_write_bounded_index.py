import pytest


@pytest.mark.feature("note-write-bounded-index")
def test_the_registered_check_proves_bounded_writes_and_complete_filling() -> None:
    from scripts.swarm.fresh_proof import CHECKS

    assert CHECKS["note-write-bounded-index"]()
