"""The fresh session check of the copy a ledger write makes answers no once the copy is made under the lock or a refused
plan batch copies the ledger or leaves a change."""

import copy
from typing import Any, cast

import pytest

from scripts.feature_checks import ledger_copy_before_lock
from scripts.swarm import fresh_proof
from scripts.swarm_ledger.repository import mutation, sqlite

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_the_registered_check_passes_on_the_write_as_it_is() -> None:
    assert fresh_proof.CHECKS["ledger-copy-before-lock"] is ledger_copy_before_lock.before_lock
    assert ledger_copy_before_lock.before_lock() is True


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_the_check_fails_once_the_first_write_copies_under_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite.SQLiteLedgerRepository, "_prepare", lambda self, slug: None)
    assert ledger_copy_before_lock.copied_before() is False


@pytest.mark.feature("ledger-write-copies-before-lock")
@pytest.mark.parametrize("fault", ["copied", "changed"])
def test_the_check_fails_once_a_refused_plan_batch_is_copied_whole_or_not_undone(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def restored(leaf: tuple[Any, Any]) -> object:
        return copy.deepcopy(leaf[0]) if fault == "copied" else leaf[0]

    monkeypatch.setattr(mutation, "restored", restored)
    assert ledger_copy_before_lock.copied_before() is False


@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
def test_the_check_fails_once_an_old_copy_is_read_again_under_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare = cast(Any, sqlite.SQLiteLedgerRepository)._prepare

    def first_only(self: Any, slug: str) -> None:
        if self._cache.get(self._key(slug)) is None:
            prepare(self, slug)

    monkeypatch.setattr(sqlite.SQLiteLedgerRepository, "_prepare", first_only)
    assert ledger_copy_before_lock.copied_before() is False
