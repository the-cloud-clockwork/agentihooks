"""The fresh session check of a refused ledger write answers no once the kept copy is dropped or keeps a change."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import pytest

from scripts.feature_checks import refused_write_copy
from scripts.swarm import fresh_proof
from scripts.swarm_ledger.repository.entry import Entry, writing

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_the_registered_check_passes_on_the_write_as_it_is() -> None:
    assert fresh_proof.CHECKS["refused-write-keeps-copy"] is refused_write_copy.keeps_copy
    assert refused_write_copy.keeps_copy() is True


@pytest.mark.feature("ledger-refused-write-keeps-copy")
@pytest.mark.parametrize("fault", ["dropped", "changed", "copied"])
def test_the_check_fails_once_the_copy_is_dropped_given_back_changed_or_made_whole_again(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    @contextmanager
    def lent(self: Entry) -> Generator[dict[str, Any]]:
        state = self.for_write()
        meta = state["_meta"]
        try:
            yield state
        except ValueError:
            left = {**state, "_meta": meta}
            self.writer = {"dropped": None, "changed": left, "copied": writing(self.fragments)}[fault]
            raise

    monkeypatch.setattr(Entry, "lent", lent)
    assert refused_write_copy.given_back() is False
