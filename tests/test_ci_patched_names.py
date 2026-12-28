import sys
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "patched names"
CHECK = "scripts/ci_patched_names.py"
INTENT = "scripts/gates/intent.py"
TRACE = "scripts/swarm/trace_plan.py"
LAZY = '\n\ndef __getattr__(name):\n    if name == "SIZES":\n        return 1\n    raise AttributeError(name)\n'
RULES = "def _rules(by):\n    return by\n\n\ndef coverage_rulings():\n    return _rules(1)\n" + LAZY
BEYOND = "def _stands():\n    return 1\n\n\ndef _beyond_ruling():\n    return {}\n"
FRESH = "tests/swarm/test_fresh_checks.py"
ENFORCEMENT = "hooks/context/enforcement.py"
SHARED = "tests/conftest.py"
CONDITIONS = "tests/test_conditions.py"
PATHS = "def _counter_path():\n    return 1\n\n\ndef _delivery_path():\n    return 2\n"
SHARED_LOOP = """def _isolate_real_user_paths(monkeypatch, fake_state_dir):
    from hooks.context import enforcement

    monkeypatch.setattr("hooks.context.conditions.runtime_dir", lambda: fake_state_dir / "conditions")
    for _name, _file in (
        ("_counter_path", "enforcement_counters.json"),
        ("_delivery_path", "enforcement_delivery_state.json"),
    ):
        monkeypatch.setattr(enforcement, _name, lambda f=_file: fake_state_dir / f)
"""
CONDITIONS_LOOP = """def isolated_hook(layers, monkeypatch, tmp_path):
    for name in ("_counter_path", "_delivery_path"):
        monkeypatch.setattr(f"hooks.context.enforcement.{name}", lambda n=name: tmp_path / f"{n}.json")
    for flag in ("BRAIN_ENABLED", "BROADCAST_ENABLED", "QUOTA_USAGE_INJECTION_ENABLED"):
        monkeypatch.setattr(f"hooks.config.{flag}", False)
    return layers
"""
SCOPE = """from unittest.mock import patch


def test_the_scope_ruling_check() -> None:
    from scripts.gates import intent

    with patch.object(intent, "_stands", return_value=True):
        pass
    with patch.object(intent, "_beyond_ruling", return_value={}):
        pass
"""
COVERAGE = """from unittest.mock import patch


def test_the_coverage_ruling_check() -> None:
    from scripts.gates import intent
    from scripts.swarm import coverage_ruling_check, trace_plan

    with patch.object(trace_plan, "_rules", return_value=True):
        pass


def test_the_weaken_ruling_check() -> None:
    from scripts.gates import intent
    from scripts.swarm import coverage_ruling_check, trace_plan

    with patch.object(trace_plan, "_rules", return_value=True):
        pass
"""


@pytest.fixture
def held(repo: Path) -> Path:
    _commit(repo, {CHECK: "", INTENT: BEYOND, TRACE: RULES, "scripts/other/intent.py": BEYOND}, "held")
    return repo


def _grade(root: Path, files: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> int:
    """Commit the change and run the stage as the push check does."""
    _git(root, "branch", "-f", "base")
    _commit(root, files, "change")
    command = dict(ci_prepush.plan(root, "base", root.parent / "grade"))[STEP]
    assert command[:3] == [sys.executable, "-m", "scripts.ci_patched_names"]
    monkeypatch.chdir(root)
    return import_module(command[2]).main(command[3:])


@pytest.mark.feature("prepush-patched-names")
def test_the_removed_helper_of_the_scope_ruling_check_is_refused_with_its_test(
    held: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(held, {FRESH: SCOPE}, "tests")

    assert _grade(held, {INTENT: BEYOND.replace("_beyond_ruling", "_findings")}, monkeypatch) == 1

    assert capsys.readouterr().out.endswith(
        "patched names: 1 errors in 1 changed modules\n"
        f"::error::{FRESH}:9 test_the_scope_ruling_check patches _beyond_ruling of scripts.gates.intent, which this "
        "push takes away; patch a name the module has now\n"
    )


@pytest.mark.feature("prepush-patched-names")
def test_the_renamed_helper_of_the_two_ruling_checks_is_refused_with_both_tests(
    held: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(held, {FRESH: COVERAGE}, "tests")

    assert _grade(held, {TRACE: RULES.replace("_rules", "rules")}, monkeypatch) == 1

    said = capsys.readouterr().out
    assert "patched names: 2 errors in 1 changed modules\n" in said
    for named in (f"{FRESH}:8 test_the_coverage_ruling_check", f"{FRESH}:16 test_the_weaken_ruling_check"):
        assert f"::error::{named} patches _rules of scripts.swarm.trace_plan, which this push takes away" in said


@pytest.mark.feature("prepush-patched-names")
def test_the_same_push_with_its_tests_repaired_passes(held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit(held, {FRESH: COVERAGE}, "tests")
    change = {TRACE: RULES.replace("_rules", "rules"), FRESH: COVERAGE.replace("_rules", "rules")}

    assert _grade(held, change, monkeypatch) == 0


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(
    "text",
    [
        SCOPE.replace("scripts.gates", "scripts.other"),
        SCOPE.replace("scripts.gates", "scripts.other")
        + "\n\ndef test_b() -> None:\n    from scripts.gates import intent\n",
        'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.other.intent._beyond_ruling", 1)\n',
        "from scripts.gates import intent\n\n\ndef test_a(monkeypatch, intent):\n"
        '    monkeypatch.setattr(intent, "_beyond_ruling", 1)\n',
        "from scripts.gates import intent\n\n\ndef test_a(monkeypatch):\n"
        '    monkeypatch.setattr(intent, "_beyond_ruling", 1, raising=False)\n',
        'from unittest.mock import patch\n\nP = patch("scripts.gates.intent._beyond_ruling", create=True)\n',
        'from scripts.gates import intent\n\nNAMES = {"_beyond_ruling": intent}\n',
    ],
    ids=["other module", "both modules", "other module as text", "argument", "raising", "create", "no patch"],
)
def test_a_name_no_test_patches_in_the_changed_module_passes(
    held: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    _commit(held, {FRESH: text}, "tests")

    assert _grade(held, {INTENT: BEYOND.replace("_beyond_ruling", "_findings")}, monkeypatch) == 0


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(
    "text",
    [
        'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.gates.intent._beyond_ruling", 1)\n',
        'from unittest import mock\n\n\n@mock.patch("scripts.gates.intent._beyond_ruling")\ndef test_a(stood):\n    pass\n',
        'import scripts.gates.intent\n\n\ndef test_a(monkeypatch):\n    monkeypatch.delattr(scripts.gates.intent, "_beyond_ruling")\n',
        'import scripts.gates.intent as gate\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(gate, "_beyond_ruling", 1)\n',
        "from typing import Any\nfrom importlib import import_module\n\n\ndef test_a(monkeypatch):\n"
        '    gate: Any = import_module("scripts.gates.intent")\n    monkeypatch.setattr(gate, "_beyond_ruling", 1)\n',
        "from scripts import runner\n\n\nclass TestA:\n    def test_a(self, monkeypatch):\n"
        '        monkeypatch.setattr(\n            runner.intent,\n            "_beyond_ruling",\n            1,\n        )\n',
        'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.gates.intent._beyond_ruling", "x")\n',
        'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.gates." + "intent._beyond" + "_ruling", 1)\n',
        "from scripts.gates import intent\n\n\ndef test_a(monkeypatch):\n    for kind in ["
        '"beyond"]:\n        monkeypatch.setattr(intent, f"_{kind}_ruling", 1)\n',
        "from unittest.mock import patch\n\n\ndef test_a():\n    for area in ("
        '"other", "gates"):\n        for name in {"_beyond_ruling"}:\n'
        '            with patch(\n                f"scripts.{area}.intent.{name}",\n                return_value=1,\n'
        "            ):\n                pass\n",
        "def test_a(monkeypatch):\n    for owner, name, value in "
        '(("scripts.gates.intent", "_beyond_ruling", object()),):\n'
        '        monkeypatch.setattr(owner + "." + name, value)\n',
    ],
    ids=[
        "whole text",
        "decorator",
        "import",
        "import as",
        "import_module",
        "through another module",
        "text for text",
        "joined text",
        "part from a loop",
        "loop in a loop",
        "loop over rows",
    ],
)
def test_each_way_a_test_patches_a_name_by_text_is_seen(
    held: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    _commit(held, {FRESH: text, "scripts/runner.py": "from scripts.gates import intent\n"}, "tests")

    assert _grade(held, {INTENT: BEYOND.replace("_beyond_ruling", "_findings")}, monkeypatch) == 1

    assert " test_a patches _beyond_ruling of scripts.gates.intent, " in capsys.readouterr().out


@pytest.mark.feature("prepush-patched-names")
def test_the_helper_two_loops_patched_is_refused_with_both_files(
    held: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(held, {ENFORCEMENT: PATHS, SHARED: SHARED_LOOP, CONDITIONS: CONDITIONS_LOOP}, "tests")

    assert _grade(held, {ENFORCEMENT: PATHS.replace("_counter_path", "_other_path")}, monkeypatch) == 1

    taken = "_counter_path of hooks.context.enforcement, which this push takes away; patch a name the module has now\n"
    assert capsys.readouterr().out.endswith(
        "patched names: 2 errors in 1 changed modules\n"
        f"::error::{SHARED}:9 _isolate_real_user_paths patches {taken}"
        f"::error::{CONDITIONS}:3 isolated_hook patches {taken}"
    )


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(
    "body",
    [
        'monkeypatch.setattr(f"scripts.{area()}.intent._beyond_ruling", 1)',
        "monkeypatch.setattr(intent, f\"{'_beyond_ruling'!r}\", 1)",
        "for name in NAMES:\n        monkeypatch.setattr(intent, name, 1)",
        'for name in ("_beyond_ruling",):\n        name = area(name)\n        monkeypatch.setattr(intent, name, 1)',
        'for name in ("_beyond_ruling",):\n        if hasattr(intent, name):\n'
        "            monkeypatch.setattr(intent, name, 1)",
        'for name in ("_beyond_ruling",):\n        hasattr(intent, name) and monkeypatch.setattr(intent, name, 1)',
        'for name in ("_beyond_ruling",):\n        def each(name):\n            monkeypatch.setattr(intent, name, 1)',
        'for name in ("_beyond_ruling",):\n        for name in NAMES:\n            monkeypatch.setattr(intent, name, 1)',
        'for name in ("_beyond_ruling",):\n        area(name)\n    monkeypatch.setattr(intent, name, 1)',
        'for owner, name in (("scripts.gates", "_stands"), ("scripts.other", "_beyond_ruling")):\n'
        '        monkeypatch.setattr(f"{owner}.intent.{name}", 1)',
        'for name in ("_beyond_ruling",):\n        monkeypatch.setattr(intent, name, 1, raising=False)',
        'for *_, name in (("_beyond_ruling", *NAMES, "_stands"),):\n        monkeypatch.setattr(intent, name, 1)',
    ],
    ids=[
        "part from a call",
        "part written otherwise",
        "loop over a name",
        "stored again",
        "branch",
        "branch in one line",
        "argument",
        "loop of the same name",
        "after the loop",
        "parts of two rows",
        "raising",
        "rows of another length",
    ],
)
def test_a_built_name_that_is_not_plain_text_or_not_of_the_module_passes(
    held: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    text = (
        f'from scripts.gates import intent\n\nNAMES = ("_beyond_ruling",)\n\n\ndef test_a(monkeypatch):\n    {body}\n'
    )
    _commit(held, {FRESH: text}, "tests")

    assert _grade(held, {INTENT: BEYOND.replace("_beyond_ruling", "_findings")}, monkeypatch) == 0


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(
    ("before", "after", "refused"),
    [
        ("import time\n", "import json\n", 1),
        ("from os import path as time\n", "from os import path\n", 1),
        ("time = 1\n", "", 1),
        ("class time:\n    pass\n", "def outer():\n    time = 1\n", 1),
        ("import time\n", "try:\n    import time\nexcept ImportError:\n    pass\n", 0),
        ("time = 1\n", "from os import path as time\n", 0),
        ("time = 1\n", LAZY.replace("SIZES", "time"), 0),
        ("time = 1\n", LAZY, 1),
        ("time = 1\n", "from scripts.alpha import *\n", 0),
    ],
    ids=[
        "import",
        "import as",
        "value",
        "class",
        "inside a try",
        "now imported",
        "answered lazily",
        "not answered",
        "star import",
    ],
)
def test_a_name_counts_as_taken_when_the_module_no_longer_holds_it(
    held: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str, refused: int
) -> None:
    text = 'from scripts import tool\n\n\ndef test_a(monkeypatch):\n    monkeypatch.setattr(tool, "time", 1)\n'
    _commit(held, {"scripts/tool.py": before, FRESH: text}, "tests")

    assert _grade(held, {"scripts/tool.py": after}, monkeypatch) == refused


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(("target", "refused"), [("scripts/gates/intent/__init__.py", 0), ("scripts/moved.py", 1)])
def test_a_moved_module_is_refused_unless_it_became_a_package_of_its_name(
    held: Path, monkeypatch: pytest.MonkeyPatch, target: str, refused: int
) -> None:
    _commit(
        held, {FRESH: 'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.gates.intent._stands", 1)\n'}, "tests"
    )
    _git(held, "rm", "-q", INTENT)

    assert _grade(held, {target: BEYOND}, monkeypatch) == refused


@pytest.mark.feature("prepush-patched-names")
def test_a_package_keeps_the_name_of_a_module_inside_it(held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = "scripts/gates/__init__.py"
    text = 'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.gates.intent", 1)\n'
    _commit(held, {package: "from scripts.gates import intent\n", FRESH: text}, "tests")

    assert _grade(held, {package: ""}, monkeypatch) == 0


@pytest.mark.feature("prepush-patched-names")
def test_a_name_two_modules_import_from_each_other_passes(held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    circle = {"scripts/one.py": "from scripts.two import gate\n", "scripts/two.py": "from scripts.one import gate\n"}
    text = 'def test_a(monkeypatch):\n    monkeypatch.setattr("scripts.one.gate._beyond_ruling", 1)\n'
    _commit(held, {**circle, FRESH: text}, "tests")

    assert _grade(held, {INTENT: BEYOND.replace("_beyond_ruling", "_findings")}, monkeypatch) == 0


@pytest.mark.feature("prepush-patched-names")
def test_the_stage_is_left_out_of_a_push_of_no_module_and_of_a_repository_without_the_check(
    held: Path, tmp_path: Path
) -> None:
    _git(held, "branch", "-f", "base")
    _commit(held, {"docs/page.md": "x\n", "tests/test_alpha.py": "A = 2\n"}, "no module")
    assert STEP not in dict(ci_prepush.plan(held, "base", tmp_path / "none"))

    _commit(held, {INTENT: "A = 1\n"}, "module")
    assert STEP in dict(ci_prepush.plan(held, "base", tmp_path / "module"))

    _git(held, "rm", "-q", CHECK)
    _git(held, "commit", "-q", "-m", "without")
    assert STEP not in dict(ci_prepush.plan(held, "base", tmp_path / "without"))


@pytest.mark.feature("prepush-patched-names")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_stage_is_left_out_once_its_hold_is_retired(
    held: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_patched_names_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _git(held, "branch", "-f", "base")
    _commit(held, {INTENT: "A = 1\n"}, "module")

    assert (STEP in dict(ci_prepush.plan(held, "base", tmp_path / "grade"))) is planned
