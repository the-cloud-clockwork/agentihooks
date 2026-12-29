import sys
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests import test_docs_module_groups
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "module groups page"
CHECK = "scripts/module_groups.py"
PAGE = "docs/reference/module-groups.md"
LISTED = """# Groups

## Failing groups

None.

## Groups

| Group | Modules | Mark |
|---|---|---|
| Hub | 2 | works |

## Members

### Hub

- `scripts/hub`: `lease`, `runner`
"""


@pytest.fixture
def paged(repo: Path) -> Path:
    _commit(repo, {CHECK: "", PAGE: LISTED, "scripts/hub/lease.py": "L = 1\n", "scripts/hub/runner.py": "R = 1\n"}, "p")
    _git(repo, "branch", "-f", "base")
    return repo


def _grade(repo: Path, grade: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Run the step as the prepush check does, from the repository root; a plan without the step refuses nothing."""
    command = dict(ci_prepush.plan(repo, "base", grade)).get(STEP)
    if command is None:
        return 0
    assert command[:3] == [sys.executable, "-m", "scripts.module_groups"]
    monkeypatch.chdir(repo)
    return import_module(command[2]).main(command[3:])


@pytest.mark.feature("prepush-module-page")
def test_a_new_module_missing_from_the_page_is_refused_by_name(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(paged, {"scripts/hub/fresh.py": "F = 1\n"}, "new")

    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "module groups page: 1 new faults\n"
        "::error::scripts/hub/fresh.py stands in no group; correct docs/reference/module-groups.md\n"
    )


@pytest.mark.feature("prepush-module-page")
def test_a_moved_module_is_refused_under_its_old_and_its_new_name(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(paged, "mv", "scripts/hub/lease.py", "scripts/hub/claim.py")
    _git(paged, "commit", "-q", "-m", "move")

    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1

    said = capsys.readouterr().out
    assert "::error::scripts/hub/claim.py stands in no group; " in said
    assert "::error::scripts/hub/lease.py is listed but gone; " in said


@pytest.mark.feature("prepush-module-page")
def test_a_push_that_corrects_the_page_passes_beside_an_untracked_draft(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(paged, "rm", "-q", "scripts/hub/lease.py")
    _commit(paged, {"scripts/hub/fresh.py": "F = 1\n", PAGE: LISTED.replace("`lease`", "`fresh`")}, "swap")
    (paged / "scripts/hub/draft.py").write_text("D = 1\n")

    assert STEP in dict(ci_prepush.plan(paged, "base", tmp_path / "plan"))
    assert _grade(paged, tmp_path / "grade", monkeypatch) == 0


@pytest.mark.feature("prepush-module-page")
def test_a_fault_the_base_already_has_does_not_refuse_another_push(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(paged, {"scripts/hub/theirs.py": "T = 1\n"}, "theirs")
    _git(paged, "branch", "-f", "base")
    _commit(paged, {"scripts/hub/mine.py": "M = 1\n"}, "mine")

    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1

    said = capsys.readouterr().out
    assert "scripts/hub/mine.py" in said
    assert "scripts/hub/theirs.py" not in said


@pytest.mark.feature("prepush-module-page")
def test_a_push_that_brings_the_page_is_graded_against_a_base_without_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, {CHECK: "", PAGE: LISTED, "scripts/hub/lease.py": "L = 1\n"}, "page")

    assert _grade(repo, tmp_path / "grade", monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "module groups page: 1 new faults\n"
        "::error::scripts/hub/runner.py is listed but gone; correct docs/reference/module-groups.md\n"
    )


@pytest.mark.feature("prepush-module-page")
def test_the_prepush_check_and_the_page_test_refuse_by_the_same_functions(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(paged, {"scripts/hub/fresh.py": "F = 1\n"}, "new")
    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1
    shared = import_module("scripts.module_groups")
    assert test_docs_module_groups.faults is shared.faults
    assert test_docs_module_groups.deletion_faults is shared.deletion_faults

    monkeypatch.setattr(shared, "faults", lambda page, found: [f"planted fault of {len(found)}"])
    monkeypatch.setattr(shared, "deletion_faults", lambda page, found: [f"planted deletion of {len(found)}"])
    assert _grade(paged, tmp_path / "again", monkeypatch) == 1

    said = capsys.readouterr().out
    assert "::error::planted fault of 3; " in said
    assert "::error::planted deletion of 3; " in said


@pytest.mark.feature("prepush-module-page")
def test_the_step_runs_only_for_a_push_that_adds_or_removes_a_module_of_the_page(paged: Path, tmp_path: Path) -> None:
    others = {"scripts/hub/lease.py": "L = 2\n", "scripts/other.py": "O = 1\n", "scripts/hub/notes.md": "n\n"}
    _commit(paged, others, "others")
    assert STEP not in dict(ci_prepush.plan(paged, "base", tmp_path / "others"))

    _git(paged, "rm", "-q", "scripts/hub/lease.py")
    _git(paged, "commit", "-q", "-m", "gone")
    assert STEP in dict(ci_prepush.plan(paged, "base", tmp_path / "gone"))


@pytest.mark.feature("docs-name-existing-modules")
def test_a_push_that_removes_a_file_a_page_still_names_is_refused_by_page_and_name(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(paged, {"docs/guide.md": "`scripts/tool.py`, `scripts/lost.py`\n", "scripts/tool.py": "T = 1\n"}, "guide")
    _git(paged, "branch", "-f", "base")
    _git(paged, "rm", "-q", "scripts/tool.py")
    _git(paged, "commit", "-q", "-m", "gone")

    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "module groups page: 1 new faults\n"
        "::error::docs/guide.md names scripts/tool.py, which does not exist; correct the page, or list a sample name or "
        "a name of another repository in tests/DOCS_ABSENT_NAMES.json\n"
    )


@pytest.mark.feature("docs-name-existing-modules")
def test_a_push_that_changes_a_page_is_refused_until_its_sample_name_is_listed(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(paged, {"docs/guide.md": "`scripts/sample.py`\n"}, "guide")
    assert _grade(paged, tmp_path / "grade", monkeypatch) == 1
    assert "::error::docs/guide.md names scripts/sample.py, which does not exist; " in capsys.readouterr().out

    _commit(paged, {"tests/DOCS_ABSENT_NAMES.json": '{"docs/guide.md": ["scripts/sample.py"]}\n'}, "list")
    assert STEP in dict(ci_prepush.plan(paged, "base", tmp_path / "plan"))
    assert _grade(paged, tmp_path / "again", monkeypatch) == 0


@pytest.mark.feature("docs-name-existing-modules")
def test_a_history_page_starts_no_step(paged: Path, tmp_path: Path) -> None:
    _commit(paged, {"docs/research/rate.md": "`scripts/gone.py`\n", "changelog.d/b.md": "`scripts/gone.py`\n"}, "past")
    assert STEP not in dict(ci_prepush.plan(paged, "base", tmp_path / "grade"))


@pytest.mark.feature("prepush-module-page")
@pytest.mark.parametrize("missing", [CHECK, PAGE])
def test_the_step_is_left_out_of_a_repository_without_the_check_or_the_page(
    paged: Path, tmp_path: Path, missing: str
) -> None:
    _commit(paged, {"scripts/hub/fresh.py": "F = 1\n"}, "new")
    assert STEP in dict(ci_prepush.plan(paged, "base", tmp_path / "whole"))

    _git(paged, "rm", "-q", missing)
    _git(paged, "commit", "-q", "-m", "without")
    assert STEP not in dict(ci_prepush.plan(paged, "base", tmp_path / "without"))


@pytest.mark.feature("prepush-module-page")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    paged: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_module_page_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(paged, {"scripts/hub/fresh.py": "F = 1\n"}, "new")

    assert (STEP in dict(ci_prepush.plan(paged, "base", tmp_path / "grade"))) is planned
