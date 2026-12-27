from typing import Any

import pytest

from scripts import dep_names
from scripts.feature_checks import added_method_narrow
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-follows-changed-names")
def test_registered_added_method_check_observes_precise_selection() -> None:
    assert fresh_proof.CHECKS["added-method-narrow"] is added_method_narrow.precise
    assert added_method_narrow.precise()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("fault", ["missing", "all", "local", "keyword", "inspection", "signature"])
def test_added_method_check_rejects_missing_or_excessive_selection(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    readers = dep_names.readers

    def broken(
        manifest: dict[str, Any], changes: list[tuple[str, str | None, str | None]], tree: dict[str, str]
    ) -> set[str]:
        found = readers(manifest, changes, tree)
        source = tree["scripts/use.py"]
        if fault == "missing":
            return set()
        if fault == "all":
            return set(manifest["tests"])
        if fault == "local" and "key = 1" in source:
            return set(manifest["tests"])
        if fault == "keyword" and "key=str" in source:
            return set(manifest["tests"])
        if fault == "inspection" and "hasattr" in source:
            return set()
        if fault == "signature" and "def key(" in (changes[0][1] or ""):
            return set()
        return found

    monkeypatch.setattr(dep_names, "readers", broken)
    assert not added_method_narrow.precise()
