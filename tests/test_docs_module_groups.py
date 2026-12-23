"""Every coordination module stands in exactly one group of docs/reference/module-groups.md, and each group has a mark."""

import re
from collections import Counter
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/reference/module-groups.md"
FOLDERS = ("swarm", "swarm_v2", "swarm_ledger", "hive", "hub", "events", "inbox", "gates", "tick")
MARKS = {"works", "fails", "unknown"}
MEMBERS = re.compile(r"- `(?P<folder>scripts/[\w/]+)`: (?P<names>`\w+`(?:, `\w+`)*)")


def section(page: str, title: str) -> list[str]:
    """Return the lines under a level two heading, up to the next one."""
    return page.partition(f"\n## {title}\n")[2].partition("\n## ")[0].splitlines()


def modules(root: Path) -> set[str]:
    """Return every Python module of the coordination folders as a path below the repository root."""
    return {
        path.relative_to(root).as_posix() for folder in FOLDERS for path in (root / "scripts" / folder).rglob("*.py")
    }


def members(page: str) -> dict[str, list[str]]:
    """Return the module paths listed under each group heading of the Members section."""
    groups: dict[str, list[str]] = {}
    title = ""
    for line in section(page, "Members"):
        if line.startswith("### "):
            title = line.removeprefix("### ")
            groups[title] = []
        elif match := MEMBERS.fullmatch(line):
            groups[title] += [f"{match['folder']}/{name}.py" for name in re.findall(r"\w+", match["names"])]
    return groups


def marks(page: str) -> dict[str, str]:
    """Return the mark of each group row of the Groups table."""
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section(page, "Groups") if line]
    return {row[0]: row[-1] for row in rows[2:]}


def faults(page: str, found: set[str]) -> list[str]:
    """Return one line per module that is not in exactly one group and per group whose mark or listing is off."""
    groups, marked = members(page), marks(page)
    listed = Counter(path for paths in groups.values() for path in paths)
    failing = {line.removeprefix("- ") for line in section(page, "Failing groups") if line.startswith("- ")}
    lines = [line for line in section(page, "Members") if line and not line.startswith("### ")]
    return [
        *(f"member line cannot be read: {line}" for line in lines if not MEMBERS.fullmatch(line)),
        *(f"{path} stands in no group" for path in sorted(found - listed.keys())),
        *(f"{path} is listed but gone" for path in sorted(listed.keys() - found)),
        *(f"{path} is listed {count} times" for path, count in sorted(listed.items()) if count > 1),
        *(f"{title} has no members or no table row" for title in sorted(groups.keys() ^ marked.keys())),
        *(f"{title} lists no module" for title, paths in sorted(groups.items()) if not paths),
        *(f"{title} has the mark {mark}" for title, mark in sorted(marked.items()) if mark not in MARKS),
        *(
            f"{title} differs between its mark and the failing list"
            for title in sorted(failing ^ {title for title, mark in marked.items() if mark == "fails"})
        ),
    ]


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


COMMIT = re.compile(r"\[`[0-9a-f]{9}`\]\(https://github\.com/the-cloud-clockwork/agentihooks/commit/[0-9a-f]{40}\)")


def rows(page: str, title: str) -> list[list[str]]:
    """Return the cells of each body row of the table under a level two heading."""
    lines = [line for line in section(page, title) if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def deletion_faults(page: str, found: set[str]) -> list[str]:
    """Return one line per failing group with no order, deletion with no commit or module left, and unproven unknown."""
    deleted = {row[0]: row for row in rows(page, "Deleted groups")}
    unknown = {title for title, mark in marks(page).items() if mark == "unknown"}
    proofs = {row[0] for row in rows(page, "What would prove an unknown group") if row[1]}
    return [
        *(
            f"{row[0]} fails and names no operator order"
            for row in rows(page, "Groups")
            if row[-1] == "fails" and "operator order" not in " ".join(row)
        ),
        *(f"{title} names no commit" for title, row in deleted.items() if not COMMIT.fullmatch(row[2])),
        *(
            f"{title} names no module"
            for title, row in deleted.items()
            if not re.findall(r"`(scripts/[\w/]+\.py)`", row[1])
        ),
        *(
            f"{path} of {title} is still there"
            for title, row in deleted.items()
            for path in re.findall(r"`(scripts/[\w/]+\.py)`", row[1])
            if path in found
        ),
        *(f"{title} differs between its mark and the proofs" for title in sorted(unknown ^ proofs)),
    ]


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
