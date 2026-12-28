import json
from pathlib import Path

import pytest

from hooks.context import conditions
from scripts import ttl
from scripts.feature_checks import shipped_guards
from scripts.swarm import fresh_proof

CHECK = "shipped-guards-renewed"


@pytest.fixture(autouse=True)
def real_end_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttl, "STANDING_SHIPPED_AT_MS", 1_798_070_400_000)


@pytest.mark.feature("shipped-guards-judged")
def test_the_registered_check_reads_the_shipped_table() -> None:
    assert fresh_proof.CHECKS[CHECK] is shipped_guards.answered
    assert shipped_guards.unanswered() == []
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("shipped-guards-judged")
def test_a_guard_that_ends_with_no_word_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "silent.py": {"at": "2026-12-24"},
        "renewed.py": {"at": "2026-12-24", "renewed_at": "2026-12-28"},
        "ended.py": {"at": "2026-12-24", "ended": "it stopped only right work"},
    }
    table = tmp_path / conditions.ENDS_FILE
    table.write_text(json.dumps({"conditions": rows}))
    monkeypatch.setattr(conditions, "PACKAGE_ENDS_FILE", table)
    assert shipped_guards.unanswered() == ["silent.py"]
    assert fresh_proof.CHECKS[CHECK]() is False
