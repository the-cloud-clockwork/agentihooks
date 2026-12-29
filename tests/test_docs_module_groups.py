"""Every coordination module stands in exactly one group of docs/reference/module-groups.md, and each group has a mark."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import module_groups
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


GUIDE = "docs/guide.md"
SAMPLES = "tests/DOCS_ABSENT_NAMES.json"
KEPT = {
    "hooks/mcp/tools/__init__.py": "CATEGORY_MODULES = {}\n",
    "hooks/mcp/tools/channels.py": "TOOLS = ()\n",
    "scripts/install.py": "",
    ".github/checks/lint.py": "",
}


def name_faults(files: dict[str, str]) -> list[str]:
    """Return the faults of the names on the planted pages, beside a few modules that exist."""
    tree = KEPT | files
    return module_groups.name_faults(module_groups.Tree(frozenset(tree), tree.__getitem__))


@pytest.mark.feature("docs-name-existing-modules")
@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Registered in _registry.py.", ["_registry.py"]),
        (
            "Add it to `hooks/mcp/tools/_registry.py`, then `_registry.py` runs",
            ["_registry.py", "hooks/mcp/tools/_registry.py"],
        ),
        ("R[_registry.py] -->|import| M", ["_registry.py"]),
        ("See `.github/checks/gone.py`.", [".github/checks/gone.py"]),
        ("See `folder.with.dots/gone.py`.", ["folder.with.dots/gone.py"]),
        ("See `./folder.with.dots/gone.py`.", ["folder.with.dots/gone.py"]),
        ("See `../../folder.with.dots/gone.py`.", ["folder.with.dots/gone.py"]),
        ("See `.hidden/gone.py`.", [".hidden/gone.py"]),
        ("Run `python -m hooks.mcp.tools.registry`.", ["hooks.mcp.tools.registry"]),
        ("The step `scripts.gone.run()` ends", ["scripts.gone.run"]),
        ("`install.py`, `scripts/install.py`, `tools/channels.py` and `.github/checks/lint.py`", []),
        ("`hooks.mcp.tools`, `hooks.mcp.tools.channels.TOOLS` and `hooks.mcp.tools.CATEGORY_MODULES`", []),
        ("`hooks/mcp/tools/<category>.py`, `tests/test_*.py`, `/opt/app/gone.py`, `~/gone.py`, `$DIR/gone.py`", []),
        ("[code](../../scripts/gone.py), `./gone.py` and `../scripts/install.py`", ["gone.py", "scripts/gone.py"]),
        ("The files hooks.json, tests.yml and scripts.md, the host scripts.example-host", []),
        ("https://example.com/blob/dev/gone.py and gone.pyc", []),
    ],
)
def test_a_planted_page_is_reported_with_each_name_that_does_not_exist(text: str, gone: list[str]) -> None:
    for page in (GUIDE, "CONTRIBUTING.md", "docs/reference/deep/page.md"):
        assert name_faults({page: f"# Page\n\n{text}\n"}) == [
            f"{page} names {name}, which does not exist" for name in gone
        ]


@pytest.mark.feature("docs-name-existing-modules")
@pytest.mark.parametrize(
    "page", ["CHANGELOG.md", "Swarm-v2.md", "changelog.d/branch.md", "docs/research/rate.md", "evidence/run.md"]
)
def test_a_history_page_may_name_what_is_gone(page: str) -> None:
    assert name_faults({page: "`scripts/gone.py` and `scripts.gone`\n"}) == []


@pytest.mark.feature("docs-name-existing-modules")
@pytest.mark.parametrize(
    ("ending", "gone"),
    [
        ("", []),
        ("\n## Groups\n\n`scripts/gone.py`\n", ["scripts/gone.py"]),
        ("\n### Nested\n\n`scripts/gone.py`\n", []),
        ("\n# Another title\n\n`scripts/gone.py`\n", []),
        ("\n## Groups\n\n`scripts/gone.py`\n\n## Deleted again\n\n`scripts/other.py`", ["scripts/gone.py"]),
    ],
)
def test_only_the_deleted_section_of_a_page_may_name_what_is_gone(ending: str, gone: list[str]) -> None:
    page = "# Page\n\n## Deleted groups\n\n### Old\n\n`scripts/old.py`\n" + ending
    assert name_faults({GUIDE: page}) == [f"{GUIDE} names {name}, which does not exist" for name in gone]


@pytest.mark.feature("docs-name-existing-modules")
def test_a_listed_sample_passes_on_its_own_page_and_leaves_the_list_once_it_is_not_needed() -> None:
    listed = {GUIDE: ["scripts/install.py", "scripts/sample.py", "scripts/unused.py"], "docs/lost.md": ["a.py"]}
    pages = {GUIDE: "`scripts/sample.py`, `scripts/install.py`\n", "docs/other.md": "`scripts/sample.py`\n"}
    assert name_faults(pages | {SAMPLES: json.dumps(listed)}) == [
        f"{GUIDE} needs no entry for scripts/install.py in {SAMPLES}",
        f"{GUIDE} needs no entry for scripts/unused.py in {SAMPLES}",
        f"docs/lost.md needs no entry for a.py in {SAMPLES}",
        "docs/other.md names scripts/sample.py, which does not exist",
    ]


@pytest.mark.feature("docs-name-existing-modules")
def test_every_contributor_page_names_only_files_and_modules_that_exist() -> None:
    tree = module_groups.checkout(ROOT)
    pages = {path.relative_to(ROOT).as_posix() for path in [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]}
    assert {"CONTRIBUTING.md", "index.md", "docs/extending.md"} <= pages & tree.paths
    assert module_groups.name_faults(tree) == []


@pytest.mark.feature("docs-name-existing-modules")
@pytest.mark.parametrize("prefix", ["", "./", "../../"])
def test_a_present_file_in_a_dotted_folder_is_not_reported(prefix: str) -> None:
    assert name_faults({GUIDE: f"See `{prefix}folder.with.dots/kept.py`.", "folder.with.dots/kept.py": ""}) == []


@pytest.mark.feature("docs-name-existing-modules")
@pytest.mark.parametrize(
    "text",
    [
        "a" * 200_000,
        "a." * 100_000,
        "folder.with.dots/" * 20_000 + "unterminated",
        "../" * 20_000 + "a" * 200_000,
    ],
    ids=["long-name", "dotted-name", "many-folders", "relative-name"],
)
def test_a_long_unterminated_filename_is_checked_within_five_seconds(text: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from scripts.module_groups import Tree, absent_names; "
            "assert not absent_names(sys.stdin.read(), Tree(frozenset(), lambda _: ''))",
        ],
        input=text,
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
        cwd=ROOT,
    )


@pytest.mark.feature("docs-name-existing-modules")
def test_every_contributor_page_keeps_the_same_discovered_names() -> None:
    old_files = re.compile(
        r"(?<![\w./~<>{}$*+-])(?:\.\.?/)*((?:\.?[\w-][\w.+-]*/)*[\w-][\w.+-]*\.py)(?![\w/*+-])"
    )
    tree = module_groups.checkout(ROOT)
    empty = module_groups.Tree(frozenset(), lambda _: "")
    for path in sorted(tree.paths):
        if module_groups.contributor_page(path):
            page = tree.read(path)
            text = module_groups.DELETED.sub("", page)
            expected = set(old_files.findall(text)) | {
                name for name in module_groups.NAMED_MODULE.findall(text) if not name.endswith(module_groups.SUFFIXES)
            }
            assert module_groups.absent_names(page, empty) == expected, path
