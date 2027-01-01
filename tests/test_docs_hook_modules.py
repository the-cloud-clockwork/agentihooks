"""Every hook module and condition stands once in docs/reference/hook-modules.md with a mark and its live evidence."""

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/reference/hook-modules.md"
MARKS = {"works", "fails", "unknown"}
OUTSIDE = {"hooks/secrets.py", "hooks/filters", "hooks/lifecycle/guard.py"}
PLACE = re.compile(r"\brows? (?:above|below)\b")
COMMIT = re.compile(r"\[`[0-9a-f]{9}`\]\(https://github\.com/the-cloud-clockwork/agentihooks/commit/[0-9a-f]{40}\)")


def rows(page: str, title: str) -> list[list[str]]:
    """Return the cells of each body row of the table under a level two heading."""
    body = page.partition(f"\n## {title}\n")[2].partition("\n## ")[0]
    lines = [line for line in body.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def holds_code(path: Path) -> bool:
    """Return whether a module holds more than a docstring."""
    return any(not isinstance(node, ast.Expr) for node in ast.parse(path.read_text(encoding="utf-8")).body)


def modules(root: Path) -> set[str]:
    """Return every context module that holds code, with the modules outside that folder that refuse a call."""
    found = {path.relative_to(root).as_posix() for path in (root / "hooks/context").glob("*.py") if holds_code(path)}
    return (found - {"hooks/context/__init__.py"}) | OUTSIDE


def conditions(root: Path) -> set[str]:
    """Return the name of every condition script in this repository, without its step, matcher and suffix."""
    folders = [root / "profiles/package/conditions", root / ".agentihooks/conditions"]
    folders += (root / "profiles/package/roles").glob("*/.claude/conditions")
    paths = [path for folder in folders for path in folder.glob("*-*") if path.is_file()]
    return {path.name.rpartition("-")[2].partition(".")[0] for path in paths}


def faults(page: str, found: set[str], scripts: set[str]) -> list[str]:
    """Return one line per missing, repeated, stale or place-named row, bad mark, unproven unknown and unordered injector."""
    listed = {"Hook modules": found, "Conditions": scripts}
    lines: list[str] = []
    for title, expected in listed.items():
        table = rows(page, title)
        names = Counter(row[0].strip("`") for row in table)
        lines += [f"{name} has no row" for name in sorted(expected - names.keys())]
        lines += [f"{name} has a row but is gone" for name in sorted(names.keys() - expected)]
        lines += [f"{name} has {count} rows" for name, count in sorted(names.items()) if count > 1]
    for row in [row for title in (*listed, "Bundle conditions") for row in rows(page, title)]:
        name, effect, evidence, mark = row[0].strip("`"), row[1], row[-2], row[-1]
        if mark not in MARKS:
            lines.append(f"{name} has the mark {mark}")
        if mark == "unknown" and "Proof:" not in evidence:
            lines.append(f"{name} is unknown and names no proof")
        if PLACE.search(evidence):
            lines.append(f"{name} points at another row by its place")
        if effect.startswith("Injects only") and "Kept by" not in evidence:
            lines.append(f"{name} only injects and names no order")
    for row in rows(page, "Deleted"):
        if not COMMIT.fullmatch(row[-1]):
            lines.append(f"{row[0].strip('`')} names no commit")
        if row[0].strip("`") in found | scripts:
            lines.append(f"{row[0].strip('`')} is deleted on the page but still there")
    return lines


PLANTED = f"""
## Hook modules

| Module | Effect | Live evidence | Mark |
|---|---|---|---|
| `hooks/context/guard.py` | Refuses | 3 refusals | works |
| `hooks/context/feed.py` | Injects only | Kept by his order of 22 December | works |

## Conditions

| Condition | Effect | Live evidence | Mark |
|---|---|---|---|
| `limit` | Refuses | None seen. Proof: one refusal | unknown |

## Bundle conditions

| Condition | Effect | Live evidence | Mark |
|---|---|---|---|
| `spend` | Refuses | None seen. Proof: one refusal | unknown |

## Deleted

| What | What it injected | Commit |
|---|---|---|
| `hooks/context/banner.py` | A banner | [`{"a" * 9}`](https://github.com/the-cloud-clockwork/agentihooks/commit/{"a" * 40}) |
"""
FOUND = {"hooks/context/guard.py", "hooks/context/feed.py"}


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize(
    ("old", "new", "extra", "expected"),
    [
        ("", "", set(), []),
        ("", "", {"hooks/context/new.py"}, ["hooks/context/new.py has no row"]),
        (
            "guard.py",
            "gone.py",
            set(),
            ["hooks/context/guard.py has no row", "hooks/context/gone.py has a row but is gone"],
        ),
        ("`limit`", "`other`", set(), ["limit has no row", "other has a row but is gone"]),
        ("| 3 refusals | works |", "| 3 refusals | fine |", set(), ["hooks/context/guard.py has the mark fine"]),
        ("Kept by his order of 22 December", "Seen", set(), ["hooks/context/feed.py only injects and names no order"]),
        (
            "| 3 refusals | works |",
            "| In the session of the row above | works |",
            set(),
            ["hooks/context/guard.py points at another row by its place"],
        ),
        (
            "| `spend` | Refuses | None seen. Proof: one refusal",
            "| `spend` | Refuses | None seen. Proof: as the rows below",
            set(),
            ["spend points at another row by its place"],
        ),
        (
            "| `spend` | Refuses | None seen. Proof: one refusal",
            "| `spend` | Refuses | None seen",
            set(),
            ["spend is unknown and names no proof"],
        ),
        ("a" * 40, "a" * 12, set(), ["hooks/context/banner.py names no commit"]),
        ("banner.py", "guard.py", set(), ["hooks/context/guard.py is deleted on the page but still there"]),
        (
            "| `limit` | Refuses | None seen. Proof: one refusal | unknown |\n",
            "| `limit` | Refuses | 1 refusal | works |\n| `limit` | Refuses | 1 refusal | works |\n",
            set(),
            ["limit has 2 rows"],
        ),
    ],
)
def test_the_check_names_each_fault_of_a_planted_page(old: str, new: str, extra: set[str], expected: list[str]) -> None:
    page = PLANTED.replace(old, new) if old else PLANTED
    assert faults(page, FOUND | extra, {"limit"}) == expected


@pytest.mark.feature("hook-modules-marked")
def test_a_condition_is_named_without_its_step_matcher_and_suffix(tmp_path: Path) -> None:
    for folder, name in (
        ("profiles/package/conditions", "pre-edit+write-page_text.filter.yaml"),
        ("profiles/package/roles/qa/.claude/conditions", "stop-push_stop.py"),
        (".agentihooks/conditions", "post-bash.gh-mark.async.sh"),
    ):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / name).touch()
    assert conditions(tmp_path) == {"page_text", "push_stop", "mark"}


@pytest.mark.feature("hook-modules-marked")
def test_an_emptied_module_needs_no_row(tmp_path: Path) -> None:
    folder = tmp_path / "hooks/context"
    folder.mkdir(parents=True)
    (folder / "emptied.py").write_text('"""Emptied."""\n', encoding="utf-8")
    (folder / "guard.py").write_text('"""Refuses."""\n\nLIMIT = 1\n', encoding="utf-8")
    assert modules(tmp_path) == {"hooks/context/guard.py"} | OUTSIDE


@pytest.mark.feature("hook-modules-marked")
def test_every_hook_module_and_condition_stands_once_with_a_mark() -> None:
    assert faults(PAGE.read_text(encoding="utf-8"), modules(ROOT), conditions(ROOT)) == []
