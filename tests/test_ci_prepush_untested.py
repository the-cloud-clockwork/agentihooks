import sys
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush
from scripts.ci_mutation import plan, scope
from scripts.ci_prepush import untested
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "untested modules"
CHECK = "scripts/ci_prepush/untested.py"
HOLDS = "def load() -> int:\n    return 1\n"


@pytest.fixture
def checked(repo: Path) -> Path:
    _commit(repo, {CHECK: "", "scripts/old.py": HOLDS}, "check")
    _git(repo, "branch", "-f", "base")
    return repo


def _grade(repo: Path, grade: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Run the step as the prepush check does, from the repository root; a plan without the step refuses nothing."""
    command = dict(ci_prepush.plan(repo, "base", grade)).get(STEP)
    if command is None:
        return 0
    assert command[:3] == [sys.executable, "-m", "scripts.ci_prepush.untested"]
    monkeypatch.chdir(repo)
    return untested.main(command[3:])


@pytest.mark.feature("prepush-untested-module")
def test_a_new_module_that_no_test_reaches_is_refused_by_name_and_rule(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {"scripts/lost.py": HOLDS, "scripts/found.py": HOLDS, "tests/test_found.py": "F = 1\n"}, "new")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "untested modules: 1 errors in 2 added files\n"
        "::error::scripts/lost.py: not mutated, no matching or importing test modules; "
        "add a test module named after it or importing it\n"
    )


@pytest.mark.feature("prepush-untested-module")
def test_a_new_module_whose_name_git_quotes_is_refused(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {"scripts/café.py": HOLDS}, "new")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 1

    assert "::error::scripts/café.py: not mutated, " in capsys.readouterr().out


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(
    "files",
    [
        {"scripts/lost.py": HOLDS, "tests/test_lost.py": "L = 1\n"},
        {"scripts/lost.py": HOLDS, "tests/sub/test_gamma.py": "from scripts.lost import load\n"},
        {"scripts/lost.py": "LIMIT = 1\n"},
        {"scripts/old.py": HOLDS.replace("1", "2")},
        {"tests/sub/new_helper.py": HOLDS},
    ],
    ids=["named after it", "importing it", "no function", "changed old module", "test helper"],
)
def test_a_push_the_gate_would_mutate_or_leave_alone_passes(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    _commit(checked, files, "change")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 0


@pytest.mark.feature("prepush-untested-module")
def test_an_old_module_that_moves_passes(checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git(checked, "mv", "scripts/old.py", "scripts/moved.py")
    _git(checked, "commit", "-q", "-m", "move")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 0


LOST = {"scripts/lost.py": HOLDS}
TOOL = {".github/workflows/tool.yml": "run: python -m tests.sub.tool\n", "tests/sub/tool.py": HOLDS}


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(
    "files",
    [
        {**LOST, "tests/test_gamma.py": "from scripts import lost\n"},
        {**LOST, "tests/test_gamma.py": "PATCHED = 'scripts.lost.load'\n"},
        {**LOST, "tests/test_gamma.py": "from scripts import ｌost\n"},
        {"scripts/lost/__init__.py": HOLDS, "tests/test_gamma.py": "import scripts.lost\n"},
        {**LOST, "tests/cases.py": "from scripts import lost\n", "tests/test_gamma.py": "import tests.cases\n"},
        {
            **LOST,
            "tests/cases.py": "from scripts import lost\n",
            "tests/more.py": "import tests.cases\n",
            "tests/test_gamma.py": "import tests.more\n",
        },
        {**LOST, "tests/sub/__init__.py": "from scripts import lost\n", "tests/sub/test_gamma.py": "from . import *\n"},
        {**TOOL, "tests/sub/test_gamma.py": "from . import tool\n"},
    ],
    ids=[
        "package import",
        "patched by name",
        "other unicode form",
        "package",
        "helper",
        "helper of a helper",
        "relative import of a helper",
        "relative import of a CI helper",
    ],
)
def test_every_way_a_test_reaches_a_new_module_passes(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    _commit(checked, files, "new")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 0


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(
    ("files", "refused"),
    [
        ({**LOST, "tests/cases.py": "from scripts import lost\n"}, "scripts/lost.py"),
        ({**LOST, "tests/test_gamma.py": "# scripts lost\n"}, "scripts/lost.py"),
        ({**LOST, "tests/test_gamma.py": "from scripts import lost_and_found\n"}, "scripts/lost.py"),
        ({**TOOL, "tests/sub/test_gamma.py": "from . import other\n"}, "tests/sub/tool.py"),
    ],
    ids=["helper no test uses", "words alone", "longer name", "CI helper"],
)
def test_a_new_module_no_test_module_imports_is_refused(
    checked: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    files: dict[str, str],
    refused: str,
) -> None:
    _commit(checked, files, "new")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 1
    assert f"::error::{refused}: not mutated, " in capsys.readouterr().out


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(
    ("near", "code"), [({}, 1), ({"tests/test_near.py": "from scripts import lost\n"}, 0)], ids=["refused", "reached"]
)
def test_only_the_test_files_that_hold_the_name_are_split_into_words(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, near: dict[str, str], code: int
) -> None:
    _commit(checked, {**LOST, **near, "tests/test_far.py": "import os\n"}, "new")
    command = dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))[STEP]
    monkeypatch.chdir(checked)
    split = set()
    mentions = scope.mentions
    monkeypatch.setattr(scope, "mentions", lambda text: split.add(text) or mentions(text))

    assert untested.main(command[3:]) == code
    assert split == set(near.values())


@pytest.mark.feature("prepush-untested-module")
def test_only_the_added_module_is_compared_with_its_old_form(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(checked, {**LOST, "scripts/old.py": HOLDS.replace("1", "2")}, "new")
    command = dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))[STEP]
    monkeypatch.chdir(checked)
    compared = set()
    blob = scope.blob
    monkeypatch.setattr(scope, "blob", lambda root, rev, name: compared.add(name) or blob(root, rev, name))

    assert untested.main(command[3:]) == 1
    assert compared == {"scripts/lost.py"}


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(
    ("files", "reads"), [({"tests/test_new.py": HOLDS}, 0), ({**LOST, "scripts/more.py": HOLDS}, 1)]
)
def test_the_tests_folder_is_read_once_and_not_at_all_for_added_tests_alone(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], reads: int
) -> None:
    _commit(checked, files, "new")
    command = dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))[STEP]
    monkeypatch.chdir(checked)
    read = []
    read_tests = scope.read_tests
    monkeypatch.setattr(scope, "read_tests", lambda root: read.append(root) or read_tests(root))

    assert untested.main(command[3:]) == reads
    assert len(read) == reads


@pytest.mark.feature("prepush-untested-module")
def test_the_prepush_check_and_the_mutation_plan_refuse_by_the_same_function(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {"scripts/lost.py": HOLDS}, "new")
    monkeypatch.setattr(scope, "untested", lambda root, path, chosen: f"{path}: planted rule")

    assert _grade(checked, tmp_path / "grade", monkeypatch) == 1
    assert "::error::scripts/lost.py: planted rule; " in capsys.readouterr().out
    with pytest.raises(SystemExit, match="^scripts/lost.py: planted rule$"):
        plan.estimate(checked, {"scripts/lost.py": {2}})


@pytest.mark.feature("prepush-untested-module")
def test_the_step_is_left_out_without_an_added_python_file_or_without_the_check(checked: Path, tmp_path: Path) -> None:
    _commit(checked, {"scripts/old.py": HOLDS.replace("1", "2"), "notes.md": "x\n"}, "change")
    assert STEP not in dict(ci_prepush.plan(checked, "base", tmp_path / "changed"))

    _commit(checked, {"scripts/lost.py": HOLDS}, "new")
    assert STEP in dict(ci_prepush.plan(checked, "base", tmp_path / "added"))

    _git(checked, "rm", "-q", CHECK)
    _git(checked, "commit", "-q", "-m", "no check")
    assert STEP not in dict(ci_prepush.plan(checked, "base", tmp_path / "absent"))


@pytest.mark.feature("prepush-untested-module")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    metric = hold_expiry.HOLDS[ci_prepush.UNTESTED_HOLD].metric
    redis.set(f"{hold_expiry.KEY}:{ci_prepush.UNTESTED_HOLD}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(checked, {"scripts/lost.py": HOLDS}, "new")

    assert (STEP in dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))) is planned


@pytest.mark.feature("prepush-untested-module")
def test_the_step_stays_planned_on_a_runner_without_a_redis_client(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_prepush.stores, "redis_client", lambda environ=None: import_module("no_such_redis_client"))
    _commit(checked, {"scripts/lost.py": HOLDS}, "new")

    assert STEP in dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))
