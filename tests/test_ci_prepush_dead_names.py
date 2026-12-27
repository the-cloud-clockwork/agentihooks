import json
import re
import sys
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "dead code list"
CHECK = "scripts/ci_prepush/dead_names.py"
LIST = "tests/DEAD_CODE_ALLOWLIST.json"
TOOL = "scripts/tool.py"
KEPT = "def used():\n    return 1\n\n\nprint(used())\n"
LOST = "\n\ndef lost():\n    return 2\n"
SHADOW = "\n\nclass Shadow:\n    pass\n"
WALKER = "\n\nclass Walker(Base):\n    def visit_Name(self, node):\n        return node\n"
OPENER = "\n\nclass Opener:\n    def __enter__(self):\n        return self\n\n\nprint(Opener)\n"
ELSEWHERE = 'from scripts.tool import lost\n\nNAMES = {"lost": 1}  # lost\n'
WHOLE = KEPT + LOST + SHADOW + WALKER + OPENER
COUNTS = {"hooks/other.py": 1, TOOL: 4}


def _listed(counts: dict[str, int]) -> str:
    return json.dumps(counts, indent=1, sort_keys=True) + "\n"


@pytest.fixture
def listed(repo: Path) -> Path:
    files = {CHECK: "", TOOL: WHOLE, "hooks/other.py": ELSEWHERE, LIST: _listed(COUNTS)}
    _commit(repo, files, "listed")
    _git(repo, "branch", "-f", "base")
    return repo


def _grade(repo: Path, grade: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Run the step as the prepush check does, from the repository root; a plan without the step refuses nothing."""
    command = dict(ci_prepush.plan(repo, "base", grade)).get(STEP)
    if command is None:
        return 0
    assert command[:3] == [sys.executable, "-m", "scripts.ci_prepush.dead_names"]
    monkeypatch.chdir(repo)
    return import_module(command[2]).main(command[3:])


@pytest.mark.feature("prepush-dead-code-list")
@pytest.mark.parametrize(
    ("text", "gone"),
    [
        (WHOLE.replace(LOST, ""), "lost"),
        (WHOLE.replace(SHADOW, ""), "Shadow"),
        (WHOLE.replace(LOST, "").replace(SHADOW, ""), "Shadow, lost"),
        (WHOLE.replace("def lost()", "def found()") + "\nprint(found())\n", "lost"),
        (WHOLE.replace(LOST, "").replace("Shadow", "Ghost"), "Shadow, lost"),
    ],
    ids=["function", "class", "both", "renamed to a used name", "one removed and one renamed"],
)
def test_a_removed_name_the_list_counts_is_refused_with_the_command_that_writes_the_list(
    listed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
    gone: str,
) -> None:
    _commit(listed, {TOOL: text}, "change")

    assert _grade(listed, tmp_path / "grade", monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "dead code list: 1 errors in 1 listed files\n"
        f"::error::{TOOL} no longer defines {gone}, which {LIST} still counts; write the list anew and commit it: "
        "uv run --no-project --with vulture==2.14 python -m scripts.dead_code --write\n"
    )


@pytest.mark.feature("prepush-dead-code-list")
def test_a_deleted_file_the_list_counts_is_refused(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(listed, "mv", TOOL, "scripts/moved.py")
    _git(listed, "commit", "-q", "-m", "move")

    assert _grade(listed, tmp_path / "grade", monkeypatch) == 1

    assert f"::error::{TOOL} no longer defines Shadow, Walker, lost, which " in capsys.readouterr().out


@pytest.mark.feature("prepush-dead-code-list")
@pytest.mark.parametrize(
    "text",
    [
        WHOLE.replace(KEPT, ""),
        WHOLE.replace("def lost()", "def found()"),
        WHOLE.replace(WALKER, "\n\nclass Walker(Base):\n    pass\n"),
        WHOLE.replace("    def __enter__(self):\n        return self\n", "    pass\n"),
        WHOLE.replace("return 2", "return 3"),
    ],
    ids=["used name", "unused under both names", "method of a base", "dunder method", "changed body"],
)
def test_a_push_that_leaves_the_list_right_passes(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    _commit(listed, {TOOL: text}, "change")

    assert _grade(listed, tmp_path / "grade", monkeypatch) == 0

    assert capsys.readouterr().out.endswith("dead code list: 0 errors in 1 listed files\n")


@pytest.mark.feature("prepush-dead-code-list")
@pytest.mark.parametrize(
    "use",
    [
        "from scripts import tool\n\nprint(tool.lost())\n",
        "from scripts.tool import lost as found\n",
        'from scripts import tool\n\nprint(getattr(tool, "lost"))\n',
        '__all__ = ["lost"]\n',
    ],
    ids=["attribute", "import under another name", "getattr", "__all__"],
)
def test_a_removed_name_another_file_used_passes(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use: str
) -> None:
    _commit(listed, {"hooks/user.py": use}, "use")
    _git(listed, "branch", "-f", "base")
    _commit(listed, {TOOL: WHOLE.replace(LOST, ""), "hooks/user.py": "U = 1\n"}, "change")

    assert STEP in dict(ci_prepush.plan(listed, "base", tmp_path / "planned"))
    assert _grade(listed, tmp_path / "grade", monkeypatch) == 0


@pytest.mark.feature("prepush-dead-code-list")
def test_the_list_written_anew_passes_until_the_branch_removes_another_name(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = WHOLE.replace(LOST, "")
    _commit(listed, {TOOL: text}, "remove")
    _commit(listed, {LIST: _listed({**COUNTS, TOOL: 3})}, "write the list")
    assert _grade(listed, tmp_path / "written", monkeypatch) == 0

    _commit(listed, {TOOL: text.replace(SHADOW, "")}, "remove another")
    assert _grade(listed, tmp_path / "again", monkeypatch) == 1
    assert f"::error::{TOOL} no longer defines Shadow, which " in capsys.readouterr().out


@pytest.mark.feature("prepush-dead-code-list")
def test_the_step_is_left_out_of_a_push_that_touches_no_listed_file(listed: Path, tmp_path: Path) -> None:
    _commit(listed, {"scripts/alpha.py": "A = 2\n", "docs/page.md": "x\n"}, "change")

    assert STEP not in dict(ci_prepush.plan(listed, "base", tmp_path / "grade"))


@pytest.mark.feature("prepush-dead-code-list")
@pytest.mark.parametrize("missing", [CHECK, LIST])
def test_the_step_is_left_out_of_a_repository_without_the_check_or_the_list(
    listed: Path, tmp_path: Path, missing: str
) -> None:
    _commit(listed, {TOOL: WHOLE.replace(LOST, "")}, "remove")
    assert STEP in dict(ci_prepush.plan(listed, "base", tmp_path / "whole"))

    _git(listed, "rm", "-q", missing)
    _git(listed, "commit", "-q", "-m", "without")
    assert STEP not in dict(ci_prepush.plan(listed, "base", tmp_path / "without"))


@pytest.mark.feature("prepush-dead-code-list")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_dead_names_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(listed, {TOOL: WHOLE.replace(LOST, "")}, "remove")

    assert (STEP in dict(ci_prepush.plan(listed, "base", tmp_path / "grade"))) is planned


@pytest.mark.feature("prepush-dead-code-list")
def test_the_measurement_calls_every_refused_name_unused_and_the_named_command_writes_its_list(
    listed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import dead_code

    before = " ".join(line for lines in dead_code.hits(listed).values() for line in lines)
    _commit(listed, {TOOL: WHOLE.replace(LOST, "").replace(SHADOW, "")}, "remove")
    assert _grade(listed, tmp_path / "refused", monkeypatch) == 1
    refusal = capsys.readouterr().out.splitlines()[-1]
    gone = re.search(r"defines (.+), which ", refusal)
    assert gone is not None
    assert all(f"'{name}'" in before for name in gone[1].split(", "))

    module = "python -m scripts.dead_code --write"
    assert refusal.endswith(f"--with vulture=={dead_code.VULTURE_VERSION} {module}")
    assert dead_code.main(["--write", "--head", str(listed)]) == 0
    _git(listed, "commit", "-q", "-m", "write the list", LIST)
    assert _grade(listed, tmp_path / "written", monkeypatch) == 0
