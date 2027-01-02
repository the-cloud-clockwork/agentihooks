"""A live order that stands word for word at the start and in the record of his orders is a note of the doctrine check."""

import json
from pathlib import Path

import pytest

from hooks.context import profile_chain
from hooks.doctrine import gate
from hooks.doctrine.schema import Doctrine
from scripts.instruction_register import operator_rules
from scripts.profiles import doctrine, doctrine_check

ORDER = " ".join(f"order{number}" for number in range(60))
OTHER = " ".join(f"other{number}" for number in range(50))


def _rule(words: str, ended: str = "") -> dict[str, object]:
    return {"id": "one", "words": words, "source": {"path": "profiles/master/operator-rule-sources.md"}, "ended": ended}


def _home(root: Path, start: str, record: str, name: str = "rule/master-orders") -> Path:
    home = root / "home"
    (home / doctrine.DIR / "docs").mkdir(parents=True)
    (home / "CLAUDE.md").write_text(start)
    (home / doctrine.DIR / "docs" / "000.md").write_text(record)
    row = {"id": name, "group": name, "description": "", "place": "demand", "file": f"{doctrine.DIR}/docs/000.md"}
    found = {"home": str(home), "aliases": {}, "load": {"role": [0, 0, 0]}, "docs": [row]}
    (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps(found))
    return home


def _bundle(root: Path, record: str, rule: dict[str, object]) -> Path:
    bundle = root / "bundle"
    path = bundle / operator_rules.RECORDS
    path.parent.mkdir(parents=True)
    path.write_text(record)
    (bundle / operator_rules.REGISTER).write_text(json.dumps({"rules": [rule]}))
    return bundle


def _repeated(home: Path) -> list[tuple[str, bool]]:
    found = gate.check(Doctrine(), [], doctrine_check._compiled(home))
    return [(row.message.partition(": ")[2].split()[0], row.soft) for row in found if row.kind == "duplicate"]


@pytest.mark.feature("doctrine-recorded-orders-noted")
@pytest.mark.parametrize(
    ("rule", "recorded", "found"),
    [
        (_rule(f"Lead. {ORDER} End."), True, [("order0", True)]),
        (_rule(f"Lead. {ORDER} End.", "his later words"), True, [("order0", False)]),
        (_rule("Another order."), True, [("order0", False)]),
        (_rule(f"Lead. {ORDER} End."), False, [("order0", False)]),
    ],
)
def test_only_a_live_order_in_the_record_is_noted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rule: dict[str, object], recorded: bool, found: list[object]
) -> None:
    record = f"# Orders\n\n- Lead. {ORDER} End.\n"
    bundle = _bundle(tmp_path, record if recorded else "# Orders\n", rule)
    monkeypatch.setattr(profile_chain, "bundle_path", lambda state, environ=None: bundle)
    assert _repeated(_home(tmp_path, f"# Start\n\n- {ORDER}\n", record)) == found


@pytest.mark.feature("doctrine-recorded-orders-noted")
def test_another_repeated_passage_of_the_record_stays_a_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record = f"# Orders\n\n- Lead. {ORDER} End.\n\nTable: {OTHER} done.\n"
    bundle = _bundle(tmp_path, record, _rule(f"Lead. {ORDER} End."))
    monkeypatch.setattr(profile_chain, "bundle_path", lambda state, environ=None: bundle)
    home = _home(tmp_path, f"# Start\n\n- {ORDER}\n\nAlso {OTHER}!\n", record)
    assert _repeated(home) == [("order0", True), ("other0", False)]
