"""Every coordination module stands in exactly one group of docs/reference/module-groups.md, and each group has a mark."""

import re
from pathlib import Path

import pytest

from scripts.feature_checks import module_groups_gone
from scripts.module_groups import FOLDERS, deletion_faults, faults, modules, rows
from scripts.swarm.fresh_proof import CHECKS

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/reference/module-groups.md"

PLANTED = """
## Failing groups

- Old moves

## Groups

| Group | Modules | Mark |
|---|---|---|
| Hub | 2 | works |
| Old moves | 1 | fails |

## Members

### Hub

- `scripts/hub`: `lease`, `runner`

### Old moves

- `scripts/inbox`: `migration`
"""
PLANTED_MODULES = {"scripts/hub/lease.py", "scripts/hub/runner.py", "scripts/inbox/migration.py"}


@pytest.mark.feature("coordination-module-groups")
@pytest.mark.parametrize(
    ("old", "new", "extra", "expected"),
    [
        ("", "", set(), []),
        ("", "", {"scripts/hub/new.py"}, ["scripts/hub/new.py stands in no group"]),
        ("`lease`, ", "`lease`, `gone`, ", set(), ["scripts/hub/gone.py is listed but gone"]),
        ("`lease`, ", "`lease`, `lease`, ", set(), ["scripts/hub/lease.py is listed 2 times"]),
        (
            "### Old moves\n",
            "- `scripts/hub`: `gone`.\n\n### Old moves\n",
            set(),
            ["member line cannot be read: - `scripts/hub`: `gone`."],
        ),
        ("| 2 | works |", "| 2 | broken |", set(), ["Hub has the mark broken"]),
        ("| 2 | works |", "| 2 | fails |", set(), ["Hub differs between its mark and the failing list"]),
        ("| Hub | 2 | works |\n", "", set(), ["Hub has no members or no table row"]),
        (
            "- `scripts/inbox`: `migration`\n",
            "",
            set(),
            ["scripts/inbox/migration.py stands in no group", "Old moves lists no module"],
        ),
    ],
)
def test_the_check_names_each_fault_of_a_planted_page(old: str, new: str, extra: set[str], expected: list[str]) -> None:
    page = PLANTED.replace(old, new) if old else PLANTED
    assert faults(page, PLANTED_MODULES | extra) == expected


@pytest.mark.feature("coordination-module-groups")
def test_a_new_module_file_is_found_in_every_folder(tmp_path: Path) -> None:
    for folder in FOLDERS:
        nested = tmp_path / "scripts" / folder / "nested"
        nested.mkdir(parents=True)
        (nested / "fresh.py").touch()
    assert modules(tmp_path) == {f"scripts/{folder}/nested/fresh.py" for folder in FOLDERS}


@pytest.mark.feature("coordination-module-groups")
def test_every_coordination_module_stands_in_exactly_one_group() -> None:
    assert faults(PAGE.read_text(encoding="utf-8"), modules(ROOT)) == []


SETTLED = f"""
## Deleted groups

| Group | Modules | Commit |
|---|---|---|
| Old moves | `scripts/inbox/migration.py` | [`{"a" * 9}`](https://github.com/the-cloud-clockwork/agentihooks/commit/{"a" * 40}) |

## Groups

| Group | Modules | Mark |
|---|---|---|
| Hub | 2 | works |
| Timer | 1 | unknown |

## What would prove an unknown group

| Group | Proof |
|---|---|
| Timer | One timed run |
"""


@pytest.mark.feature("coordination-module-groups")
@pytest.mark.parametrize(
    ("old", "new", "found", "expected"),
    [
        ("", "", set(), []),
        ("| 2 | works |", "| 2 | fails |", set(), ["Hub fails and names no operator order"]),
        ("| 2 | works |", "| 2, kept by the operator order of 6 December | fails |", set(), []),
        ("a" * 40, "a" * 12, set(), ["Old moves names no commit"]),
        ("`scripts/inbox/migration.py`", "the inbox move", set(), ["Old moves names no module"]),
        ("", "", {"scripts/inbox/migration.py"}, ["scripts/inbox/migration.py of Old moves is still there"]),
        ("| Timer | One timed run |\n", "", set(), ["Timer differs between its mark and the proofs"]),
        ("| 1 | unknown |", "| 1 | works |", set(), ["Timer differs between its mark and the proofs"]),
    ],
)
def test_the_check_names_each_fault_of_a_planted_deletion(
    old: str, new: str, found: set[str], expected: list[str]
) -> None:
    assert deletion_faults(SETTLED.replace(old, new) if old else SETTLED, found) == expected


@pytest.mark.feature("coordination-module-groups")
def test_no_failing_group_is_left_and_each_deleted_group_names_its_commit() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert rows(page, "Deleted groups")
    assert deletion_faults(page, modules(ROOT)) == []


@pytest.mark.feature("coordination-module-groups")
def test_the_fresh_check_names_every_module_the_page_lists_as_deleted() -> None:
    cells = " ".join(row[1] for row in rows(PAGE.read_text(encoding="utf-8"), "Deleted groups"))
    listed = [path.replace("/", ".") for path in re.findall(r"`(scripts/[\w/]+)\.py`", cells)]
    assert sorted(module_groups_gone.DELETED) == sorted(listed)
    left, kept = (
        {name.rpartition(".")[0] for name in names} for names in (module_groups_gone.DELETED, module_groups_gone.LIVING)
    )
    assert left == kept


@pytest.mark.feature("coordination-module-groups")
def test_the_registered_fresh_check_passes_on_this_tree() -> None:
    assert CHECKS["module-groups-gone"]()


@pytest.mark.feature("coordination-module-groups")
@pytest.mark.parametrize("changed", [*module_groups_gone.DELETED, *module_groups_gone.LIVING])
def test_the_fresh_check_fails_once_a_deleted_module_is_back_or_a_living_one_is_missing(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    found = {*module_groups_gone.LIVING} ^ {changed}
    monkeypatch.setattr(module_groups_gone, "find_spec", lambda name: name in found)
    assert not module_groups_gone.gone()
