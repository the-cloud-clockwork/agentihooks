import json
import os
import resource
import subprocess
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import feature_map, type_gate

_ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.unit

ILL_TYPED = "def planted(value: int) -> str:\n    return value\n"
WELL_TYPED = "def planted(value: int) -> str:\n    return str(value)\n"
_SETTINGS = "\n".join(f"{key} = {json.dumps(value)}" for key, value in type_gate.CONFIG.items())
PYPROJECT = f"[tool.basedpyright]\n{_SETTINGS}\n"


def _tree(root: Path, files: dict[str, str], baseline: dict[str, int] | None = None) -> Path:
    for name, text in {"pyproject.toml": PYPROJECT, "hooks/__init__.py": "", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if baseline is not None:
        (root / "tests").mkdir(exist_ok=True)
        (root / type_gate.BASELINE).write_text(json.dumps(baseline))
    return root


def _grade(base: Path, head: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = type_gate.main(["--base", str(base), "--head", str(head)])
    return code, capsys.readouterr().out


def test_the_grader_pins_the_basedpyright_the_tests_install() -> None:
    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    dev = pyproject["project"]["optional-dependencies"]["dev"]
    assert f"basedpyright=={type_gate.BASEDPYRIGHT_VERSION}" in dev
    assert pyproject["tool"]["basedpyright"] == type_gate.CONFIG
    assert type_gate._basedpyright_version() == type_gate.BASEDPYRIGHT_VERSION


def test_the_config_pins_version_platform_and_strict_scope() -> None:
    assert type_gate.CONFIG == {
        "include": ["hooks", "scripts", "tests"],
        "pythonVersion": "3.12",
        "pythonPlatform": "Linux",
        "typeCheckingMode": "standard",
        "strict": ["hooks", "scripts"],
    }


def test_the_baseline_moves_only_with_the_type_gate_s_evidence() -> None:
    from scripts import threshold_pins

    assert (str(type_gate.BASELINE), "scripts.type_gate") in threshold_pins.GRADED_BY


def test_a_new_ill_typed_function_is_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {}, {})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED}, {})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "::error::hooks/planted.py has 1 type errors, more than the 0 the base allows\n" in out
    assert (
        f"::error::{type_gate.BASELINE} records 0 type errors in hooks/planted.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types\n"
    ) in out


def test_a_fixed_error_with_a_stale_baseline_is_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    head = _tree(tmp_path / "head", {"hooks/planted.py": WELL_TYPED}, {"hooks/planted.py": 1})
    assert _grade(base, head, capsys) == (0, "0 type errors in 0 files, 1 allowed, 0 errors\n")


def test_a_regenerated_baseline_is_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    head = _tree(tmp_path / "head", {"hooks/planted.py": WELL_TYPED}, {"hooks/planted.py": 1})
    assert type_gate.main(["--write", "--head", str(head)]) == 0
    assert json.loads((head / type_gate.BASELINE).read_text()) == {}
    code, out = _grade(base, head, capsys)
    assert (code, out) == (0, "0 type errors in 0 files, 1 allowed, 0 errors\n")


def test_an_unchanged_error_on_the_baseline_is_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {}, {"hooks/planted.py": 1})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    code, out = _grade(base, head, capsys)
    measured = tmp_path / "out" / "deep" / "TYPE_BASELINE.json"
    for _ in range(2):
        assert type_gate.main(["--base", str(base), "--head", str(head), "--measured", str(measured)]) == 0
        assert measured.read_text() == '{\n  "hooks/planted.py": 1\n}\n'
    capsys.readouterr()
    assert (code, out) == (0, "1 type errors in 1 files, 1 allowed, 0 errors\n")


def test_tests_are_checked_in_standard_mode(tmp_path: Path) -> None:
    untyped = "def planted(value):\n    return value\n"
    head = _tree(tmp_path, {"hooks/planted.py": untyped, "tests/test_planted.py": untyped})
    measured = type_gate.measure(head)
    assert measured.get("tests/test_planted.py", 0) == 0
    assert measured["hooks/planted.py"] >= 1


def test_a_base_without_a_baseline_grades_the_head_against_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    code, out = _grade(base, head, capsys)
    assert (code, out) == (
        0,
        f"::notice::The base carries no {type_gate.BASELINE}; this head introduces it.\n"
        "1 type errors in 1 files, 1 allowed, 0 errors\n",
    )


def test_weakened_settings_are_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {}, {})
    head = _tree(tmp_path / "head", {}, {})
    (head / "pyproject.toml").write_text(PYPROJECT.replace('strict = ["hooks", "scripts"]', "strict = []"))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert out.startswith("::error::pyproject.toml [tool.basedpyright] is ")
    assert out.endswith(f"; the type gate grades only with {type_gate.CONFIG!r}\n")


def test_a_wrong_basedpyright_version_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type_gate, "_basedpyright_version", lambda: "")
    code = type_gate.main(["--write", "--head", str(tmp_path)])
    assert (code, capsys.readouterr().out) == (
        1,
        f"::error::The type gate needs basedpyright {type_gate.BASEDPYRIGHT_VERSION}, found none.\n",
    )


def test_a_failed_checker_run_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _tree(tmp_path / "base", {}, {})
    head = _tree(tmp_path / "head", {"hooks/planted.py": WELL_TYPED}, {})
    monkeypatch.setattr(type_gate, "_basedpyright_version", lambda: type_gate.BASEDPYRIGHT_VERSION)
    monkeypatch.setattr(type_gate, "_BASEDPYRIGHT", (*type_gate._BASEDPYRIGHT, "--no-such-flag"))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert out.startswith("::error::basedpyright exited ")


def test_grading_needs_a_base(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exited:
        type_gate.main([])
    assert exited.value.code == 2
    assert capsys.readouterr().err.endswith(" error: grading needs --base\n")


def test_grade_reports_growth_and_drift_per_file() -> None:
    assert type_gate.grade({"a.py": 2}, {"a.py": 2, "b.py": 1}, {"a.py": 2, "b.py": 1}) == [
        "b.py has 1 type errors, more than the 0 the base allows"
    ]
    assert type_gate.grade({"a.py": 2}, {"a.py": 1}, {"a.py": 2}) == [
        f"{type_gate.BASELINE} records 2 type errors in a.py, the head has 1; run python -m scripts.type_gate --write"
    ]
    assert type_gate.grade({"a.py": 2}, {"a.py": 3}, None) == [
        "a.py has 3 type errors, more than the 2 the base allows",
        f"{type_gate.BASELINE} records 0 type errors in a.py, the head has 3; run python -m scripts.type_gate --write",
    ]


def test_grade_holds_drift_only_on_touched_files_and_edited_entries() -> None:
    assert type_gate.grade({"a.py": 2}, {"a.py": 1}, {"a.py": 2}, set()) == []
    assert type_gate.grade({"a.py": 2}, {"a.py": 1}, {"a.py": 2}, {"a.py"}) == []
    assert type_gate.grade({"a.py": 3}, {"a.py": 1}, {"a.py": 2}, set()) == []
    assert type_gate.grade({"a.py": 2}, {"a.py": 1}, {"a.py": 3}, set()) == [
        f"{type_gate.BASELINE} records 3 type errors in a.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types"
    ]
    assert type_gate.grade({}, {}, {"a.py": 1}, set()) == [
        f"{type_gate.BASELINE} records 1 type errors in a.py, the head has 0; "
        "run python -m scripts.ci_prepush --refresh-types"
    ]
    assert type_gate.grade({"a.py": 1}, {"a.py": 1}, {}, set()) == [
        f"{type_gate.BASELINE} records 0 type errors in a.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types"
    ]
    assert type_gate.grade({"a.py": 2}, {"a.py": 3}, {"a.py": 2}, {"a.py"}) == [
        "a.py has 3 type errors, more than the 2 the base allows",
        f"{type_gate.BASELINE} records 2 type errors in a.py, the head has 3; "
        "run python -m scripts.ci_prepush --refresh-types",
    ]


def test_grade_holds_growth_only_on_touched_files() -> None:
    assert type_gate.grade({"a.py": 2}, {"a.py": 3}, {"a.py": 2}, set()) == []
    assert type_gate.grade({}, {"a.py": 169}, {}, {"b.py"}) == []


def test_grade_reports_only_growth_for_a_new_file_absent_from_both_baselines() -> None:
    assert type_gate.grade({}, {"a.py": 1}, {}, {"a.py"}) == [
        "a.py has 1 type errors, more than the 0 the base allows",
        f"{type_gate.BASELINE} records 0 type errors in a.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types",
    ]


def test_a_baseline_merged_without_another_file_s_errors_does_not_freeze_the_next_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {"hooks/service.py": ILL_TYPED}, {})
    head = _tree(tmp_path / "head", {"hooks/service.py": ILL_TYPED, "hooks/other.py": WELL_TYPED}, {})
    assert _grade(base, head, capsys) == (0, "0 type errors in 0 files, 0 allowed, 0 errors\n")


def test_a_baseline_refresh_matching_the_measurement_is_green(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {"hooks/service.py": ILL_TYPED}, {})
    head = _tree(tmp_path / "head", {"hooks/service.py": ILL_TYPED}, {"hooks/service.py": 1})
    assert _grade(base, head, capsys) == (0, "1 type errors in 1 files, 0 allowed, 0 errors\n")


def test_a_refresh_raising_an_entry_past_the_measurement_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {"hooks/service.py": ILL_TYPED}, {})
    head = _tree(tmp_path / "head", {"hooks/service.py": ILL_TYPED}, {"hooks/service.py": 5})
    assert _grade(base, head, capsys) == (
        1,
        "1 type errors in 1 files, 0 allowed, 1 errors\n"
        f"::error::{type_gate.BASELINE} records 5 type errors in hooks/service.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types\n",
    )


def test_a_head_that_touches_a_file_over_a_stale_baseline_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {"hooks/service.py": ILL_TYPED}, {})
    head = _tree(tmp_path / "head", {"hooks/service.py": ILL_TYPED + "\nx = 1\n"}, {"hooks/service.py": 1})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "::error::hooks/service.py has 1 type errors, more than the 0 the base allows\n" in out


def test_a_base_without_a_baseline_grades_drift_on_every_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 2})
    assert _grade(base, head, capsys) == (
        1,
        f"::notice::The base carries no {type_gate.BASELINE}; this head introduces it.\n"
        "1 type errors in 1 files, 2 allowed, 1 errors\n"
        f"::error::{type_gate.BASELINE} records 2 type errors in hooks/planted.py, the head has 1; "
        "run python -m scripts.type_gate --write\n",
    )


def test_a_head_that_drops_the_baseline_is_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED})
    assert _grade(base, head, capsys) == (
        1,
        "1 type errors in 1 files, 1 allowed, 1 errors\n"
        f"::error::{type_gate.BASELINE} records 0 type errors in hooks/planted.py, the head has 1; "
        "run python -m scripts.type_gate --write\n",
    )


def test_changed_names_files_whose_contents_differ(tmp_path: Path) -> None:
    base = _tree(tmp_path / "base", {"hooks/same.py": "x = 1\n", "hooks/edited.py": "x = 1\n"})
    head = _tree(tmp_path / "head", {"hooks/same.py": "x = 1\n", "hooks/edited.py": "x = 2\n", "hooks/new.py": ""})
    paths = {"hooks/same.py", "hooks/edited.py", "hooks/new.py", "hooks/gone.py"}
    assert type_gate.changed(base, head, paths) == {"hooks/edited.py", "hooks/new.py"}


def test_a_changed_signature_reds_an_untouched_importer(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lib = "def size(value: int) -> int:\n    return value\n"
    user = "from hooks.lib import size\n\n\ndef total() -> int:\n    return size(1)\n"
    files = {"hooks/user.py": user, "hooks/other.py": ILL_TYPED}
    base = _tree(tmp_path / "base", {**files, "hooks/lib.py": lib}, {})
    head = _tree(
        tmp_path / "head",
        {**files, "hooks/lib.py": lib.replace("value: int", "value: str").replace("value\n", "len(value)\n")},
        {},
    )
    assert _grade(base, head, capsys) == (
        1,
        'hooks/user.py:5: Argument of type "Literal[1]" cannot be assigned to parameter "value" of type "str" '
        'in function "size"\n\xa0\xa0"Literal[1]" is not assignable to "str"\n'
        "1 type errors in 1 files, 0 allowed, 2 errors\n"
        "::error::hooks/user.py has 1 type errors, more than the 0 the base allows\n"
        f"::error::{type_gate.BASELINE} records 0 type errors in hooks/user.py, the head has 1; "
        "run python -m scripts.ci_prepush --refresh-types\n",
    )


@pytest.mark.parametrize(
    "path,module",
    [("hooks/a/b.py", "hooks.a.b"), ("hooks/a/__init__.py", "hooks.a"), ("scripts/c.pyi", "scripts.c")],
)
def test_module_name_maps_a_source_to_its_module(path: str, module: str) -> None:
    assert type_gate.module_name(path) == module


def test_imported_resolves_absolute_relative_and_nested_imports() -> None:
    source = (
        b"import os.path\nfrom . import sibling\nfrom .. import top\nfrom .inner import name\n"
        b"from hooks.lib import size\nimport hooks.alias.deep as deep\n\n\ndef late() -> None:\n    import json\n"
    )
    assert type_gate.imported("hooks/pkg/mod.py", source) == {
        "os",
        "os.path",
        "hooks",
        "hooks.pkg",
        "hooks.pkg.sibling",
        "hooks.top",
        "hooks.pkg.inner",
        "hooks.pkg.inner.name",
        "hooks.lib",
        "hooks.lib.size",
        "hooks.alias",
        "hooks.alias.deep",
        "json",
    }
    assert type_gate.imported("hooks/pkg/__init__.py", b"from . import sibling\nfrom .sub import x\n") == {
        "hooks",
        "hooks.pkg",
        "hooks.pkg.sibling",
        "hooks.pkg.sub",
        "hooks.pkg.sub.x",
    }


def test_importers_follow_imports_through_cycles_and_skip_unparsable_sources(tmp_path: Path) -> None:
    head = _tree(
        tmp_path,
        {
            "hooks/lib.py": "",
            "hooks/user.py": "from .lib import size\n",
            "hooks/far.py": "from hooks import user\n",
            "hooks/loop_a.py": "from hooks import loop_b, lib\n",
            "hooks/loop_b.py": "from hooks import loop_a\n",
            "hooks/other.py": "import os\n",
            "hooks/broken.py": "def (\n",
        },
    )
    assert type_gate.importers(head, type_gate.sources(head), {"hooks.lib"}) == {
        "hooks/user.py",
        "hooks/far.py",
        "hooks/loop_a.py",
        "hooks/loop_b.py",
    }


def test_graded_selects_changes_importers_and_edited_baseline_entries(tmp_path: Path) -> None:
    same = {
        "hooks/user.py": "from hooks import lib\n",
        "hooks/legacy.py": "from hooks.old import gone\n",
        "hooks/still.py": "",
        "hooks/zero.py": "",
    }
    base = _tree(tmp_path / "base", {**same, "hooks/lib.py": "x = 1\n", "hooks/old.py": ""})
    head = _tree(tmp_path / "head", {**same, "hooks/lib.py": "x = 2\n", "hooks/new.py": ""})
    base_baseline = {"hooks/still.py": 2, "hooks/x.py": 1}
    recorded = {"hooks/still.py": 1, "hooks/x.py": 1, "hooks/zero.py": 0}
    assert type_gate.graded(base, head, True) == {
        "hooks/lib.py",
        "hooks/user.py",
        "hooks/legacy.py",
        "hooks/old.py",
        "hooks/new.py",
    }
    assert type_gate.edited(base_baseline, recorded) == {"hooks/still.py"}
    assert type_gate.edited({"hooks/gone.py": 0}, {}) == set()


def _fake_checker(
    monkeypatch: pytest.MonkeyPatch, diagnostics: list[dict[str, str]], files: int = 1
) -> list[list[str]]:
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        commands.append(command)
        report = {"generalDiagnostics": diagnostics, "summary": {"filesAnalyzed": files}}
        return subprocess.CompletedProcess(command, 0, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    return commands


def test_direct_importers_stop_at_the_sources_that_import_the_modules(tmp_path: Path) -> None:
    head = _tree(
        tmp_path,
        {
            "hooks/lib.py": "",
            "hooks/user.py": "from .lib import size\n",
            "hooks/far.py": "from hooks import user\n",
            "hooks/loop_a.py": "from hooks import loop_b, lib\n",
            "hooks/loop_b.py": "from hooks import loop_a\n",
        },
    )
    assert type_gate.importers(head, type_gate.sources(head), {"hooks.lib"}, transitive=False) == {
        "hooks/user.py",
        "hooks/loop_a.py",
    }


def test_the_direct_importers_setting_measures_only_changes_and_their_direct_importers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    same = {"hooks/user.py": "from hooks import lib\n", "hooks/far.py": "from hooks import user\n"}
    recorded = {"hooks/__init__.py": 5, "hooks/far.py": 5, "hooks/lib.py": 5, "hooks/user.py": 5}
    base = _tree(tmp_path / "base", {**same, "hooks/lib.py": "x = 1\n"}, recorded)
    head = _tree(tmp_path / "head", {**same, "hooks/lib.py": "x = 2\n"}, recorded)
    runs = _record_checks(monkeypatch, head)
    measured = tmp_path / "out" / "TYPE_BASELINE.json"
    command = ["--base", str(base), "--head", str(head), "--measured", str(measured)]
    monkeypatch.setenv(type_gate.DIRECT_IMPORTERS, "1")
    assert type_gate.main(command) == 0
    assert json.loads(measured.read_text()) == {**recorded, "hooks/lib.py": 1, "hooks/user.py": 1}
    monkeypatch.delenv(type_gate.DIRECT_IMPORTERS)
    assert type_gate.main(command) == 0
    assert json.loads(measured.read_text()) == {**recorded, "hooks/far.py": 1, "hooks/lib.py": 1, "hooks/user.py": 1}
    assert runs == [["hooks/lib.py", "hooks/user.py"], ["hooks/far.py", "hooks/lib.py", "hooks/user.py"]]


def test_a_head_without_source_changes_runs_no_checker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 1})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED, "docs/notes.md": "new\n"}, {"hooks/planted.py": 1})
    commands = _fake_checker(monkeypatch, [], 0)
    measured = tmp_path / "out" / "TYPE_BASELINE.json"
    assert type_gate.main(["--base", str(base), "--head", str(head), "--measured", str(measured)]) == 0
    assert capsys.readouterr().out == "0 type errors in 0 files, 1 allowed, 0 errors\n"
    assert commands == []
    assert measured.read_text() == '{\n  "hooks/planted.py": 1\n}\n'


def test_the_measurement_checks_only_graded_sources_and_keeps_other_recorded_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = {"hooks/a.py": 1, "hooks/z.py": 2}
    base = _tree(tmp_path / "base", {"hooks/z.py": ILL_TYPED}, baseline)
    head = _tree(tmp_path / "head", {"hooks/z.py": ILL_TYPED, "hooks/a.py": ILL_TYPED}, baseline)
    commands = _fake_checker(monkeypatch, [{"file": str(head / "hooks/a.py"), "severity": "error"}])
    measured = tmp_path / "out" / "TYPE_BASELINE.json"
    assert type_gate.main(["--base", str(base), "--head", str(head), "--measured", str(measured)]) == 0
    assert capsys.readouterr().out == "1 type errors in 1 files, 3 allowed, 0 errors\n"
    assert [command[-1] for command in commands] == ["hooks/a.py"]
    assert measured.read_text() == '{\n  "hooks/a.py": 1,\n  "hooks/z.py": 2\n}\n'


def test_a_base_without_a_baseline_measures_and_records_every_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _tree(tmp_path / "base", {"hooks/a.py": ""})
    head = _tree(tmp_path / "head", {"hooks/a.py": ""}, {"hooks/a.py": 1, "hooks/__init__.py": 3})
    commands = _fake_checker(monkeypatch, [{"file": str(head / "hooks/a.py"), "severity": "error"}])
    measured = tmp_path / "out" / "TYPE_BASELINE.json"
    assert type_gate.main(["--base", str(base), "--head", str(head), "--measured", str(measured)]) == 1
    assert [command[-2:] for command in commands] == [["hooks/__init__.py", "hooks/a.py"]]
    assert measured.read_text() == '{\n  "hooks/a.py": 1\n}\n'
    assert capsys.readouterr().out.endswith(
        f"::error::{type_gate.BASELINE} records 3 type errors in hooks/__init__.py, the head has 0; "
        "run python -m scripts.type_gate --write\n"
    )


def test_drift_on_an_untouched_file_stays_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _tree(tmp_path / "base", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 2})
    head = _tree(tmp_path / "head", {"hooks/planted.py": ILL_TYPED}, {"hooks/planted.py": 2})
    assert _grade(base, head, capsys) == (0, "0 type errors in 0 files, 2 allowed, 0 errors\n")


def test_grade_treats_a_zero_record_as_no_errors() -> None:
    assert type_gate.grade({}, {}, {"a.py": 0}) == []
    assert type_gate.grade({"a.py": 0}, {"a.py": 0}, {}) == []


def test_a_pyproject_without_a_tool_table_is_red(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("")
    assert type_gate.config_errors(tmp_path) == [
        f"pyproject.toml [tool.basedpyright] is None; the type gate grades only with {type_gate.CONFIG!r}"
    ]


def test_measure_counts_every_error_in_a_file(tmp_path: Path) -> None:
    head = _tree(tmp_path, {"hooks/planted.py": ILL_TYPED + ILL_TYPED.replace("planted", "other")})
    assert type_gate.measure(head) == {"hooks/planted.py": 2}


def test_write_records_an_indented_baseline(tmp_path: Path) -> None:
    head = _tree(tmp_path, {"hooks/planted.py": ILL_TYPED}, {})
    assert type_gate.main(["--write", "--head", str(head)]) == 0
    assert (head / type_gate.BASELINE).read_text() == '{\n  "hooks/planted.py": 1\n}\n'


def test_a_checker_failure_names_its_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _tree(tmp_path / "base", {}, {})
    head = _tree(tmp_path / "head", {"hooks/planted.py": WELL_TYPED}, {})
    calls: list[dict[str, object]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(kwargs)
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        return subprocess.CompletedProcess(command, 2, "", "boom\n")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    assert _grade(base, head, capsys) == (1, "::error::basedpyright exited 2: boom\n")
    assert calls[-1] == {
        "cwd": head,
        "env": {**os.environ, "NODE_OPTIONS": "--max-old-space-size=5120"},
        "capture_output": True,
        "text": True,
    }


def test_sources_lists_checked_files_in_sorted_order(tmp_path: Path) -> None:
    files = {
        "scripts/z.py": "",
        "scripts/a/b.pyi": "",
        "tests/m.py": "",
        "hooks/notes.pyc": "",
        "hooks/__pycache__/c.py": "",
        "hooks/.hidden/d.py": "",
        "docs/e.py": "",
    }
    head = _tree(tmp_path, files)
    assert type_gate.sources(head) == ["hooks/__init__.py", "scripts/a/b.pyi", "scripts/z.py", "tests/m.py"]


def test_measure_checks_the_sorted_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    head = _tree(tmp_path, {"scripts/b.py": "", "scripts/a.py": ""})
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(
            command, 0, '{"generalDiagnostics": [], "summary": {"filesAnalyzed": 3}}', ""
        )

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    assert type_gate.measure(head) == {}
    assert commands == [
        [
            *type_gate._BASEDPYRIGHT,
            "--outputjson",
            "--project",
            str(head / "pyproject.toml"),
            "--pythonpath",
            type_gate.sys.executable,
            "hooks/__init__.py",
            "scripts/a.py",
            "scripts/b.py",
        ]
    ]


def _test_sources(root: Path, count: int) -> list[str]:
    files = [f"tests/test_{index:04}.py" for index in range(count)]
    (root / "tests").mkdir()
    for path in files:
        (root / path).write_text("")
    return files


def _record_checks(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[list[str]]:
    runs: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        checked = command[command.index("--pythonpath") + 2 :]
        runs.append(checked)
        error = {"severity": "error", "message": "Wrong", "range": {"start": {"line": 0}}}
        diagnostics = [{"file": str(root / path), **error} for path in checked]
        report = {"generalDiagnostics": diagnostics, "summary": {"filesAnalyzed": len(checked)}}
        return subprocess.CompletedProcess(command, 1, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    return runs


@pytest.mark.feature("type-gate-repeatable-counts")
@pytest.mark.parametrize(("count", "sizes"), [(200, [200]), (201, [122, 79]), (401, [122, 1, 3, 45, 126, 88, 16])])
def test_measure_checks_at_most_two_hundred_sources_per_checker_process_and_sums_their_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, sizes: list[int]
) -> None:
    files = _test_sources(tmp_path, count)
    runs = _record_checks(monkeypatch, tmp_path)
    assert type_gate.measure(tmp_path, files[::-1]) == dict.fromkeys(files, 1)
    assert [len(checked) for checked in sorted(runs)] == sizes
    assert [path for checked in sorted(runs) for path in checked] == files


@pytest.mark.feature("type-gate-one-context")
def test_a_file_counts_the_same_errors_whichever_other_files_the_gate_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _tree(tmp_path, {"hooks/a.py": "", "hooks/b.py": "", "scripts/c.py": ""})

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        checked = command[command.index("--pythonpath") + 2 :]
        before = checked[: checked.index("hooks/b.py") + 1] if "hooks/b.py" in checked else []
        diagnostics = [{"file": str(head / "hooks/b.py"), "severity": "error"} for _ in before]
        report = {"generalDiagnostics": diagnostics, "summary": {"filesAnalyzed": len(checked)}}
        return subprocess.CompletedProcess(command, 1, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    counted = [
        type_gate.measure(head, files).get("hooks/b.py")
        for files in (["hooks/b.py"], ["hooks/b.py", "scripts/c.py"], ["hooks/a.py", "hooks/b.py"], None)
    ]
    assert counted == [3, 3, 3, 3]


def _border_tree(root: Path) -> Path:
    steps = ["def step_0(n: int):\n    return n\n"]
    steps += [f"def step_{n}(n: int):\n    return step_{n - 1}(n)\n" for n in range(1, 21)]
    fillers = [f"hooks/filler_{index:02}.py" for index in range(97)]
    fillers += [f"tests/test_{index:03}.py" for index in range(200)]
    user = "from hooks.chain import step_20\n\nvalue = step_20(1)\nprint(value + 1)\n"
    files = {"hooks/chain.py": "\n\n".join(steps), "hooks/user.py": user, **dict.fromkeys(fillers, "")}
    return _tree(root, files, {})


@pytest.mark.feature("type-gate-one-context")
def test_an_added_empty_file_that_moves_the_group_borders_changes_no_other_file_s_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _border_tree(tmp_path)
    assert len(type_gate.sources(head)) == 300
    before = type_gate.main(["--tree", "--head", str(head)]), capsys.readouterr().out
    (head / "hooks/added.py").write_text("")
    after = type_gate.main(["--tree", "--head", str(head)]), capsys.readouterr().out
    assert before == (0, "0 type errors in 0 files, 0 allowed, 0 errors\n")
    assert after == before


@pytest.mark.feature("type-gate-one-context")
def test_an_added_file_read_before_another_adds_no_error_to_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _border_tree(tmp_path)
    (head / "hooks/added.py").write_text("from hooks.chain import step_20\n\nprint(step_20(1))\n")
    assert type_gate.measure(head).get("hooks/chain.py", 0) > 0
    type_gate.main(["--tree", "--head", str(head)])
    assert "hooks/chain.py" not in capsys.readouterr().out


@pytest.mark.feature("type-gate-one-context")
def test_more_files_above_their_records_than_a_second_count_takes_keep_their_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _test_sources(tmp_path, 41)
    runs = _record_checks(monkeypatch, tmp_path)
    counts = dict.fromkeys(files, 2)
    assert type_gate.settled(tmp_path, counts, {}) == counts
    assert runs == []
    assert type_gate.settled(tmp_path, counts, {files[0]: 2}) == {**dict.fromkeys(files, 1), files[0]: 2}
    assert sorted(runs) == [[path] for path in files[1:]]


@pytest.mark.feature("type-gate-one-context")
def test_an_added_file_leaves_the_files_before_every_other_source_as_they_were() -> None:
    def before(files: list[str]) -> dict[str, list[str]]:
        return {path: run[:index] for run in type_gate.runs(files) for index, path in enumerate(run)}

    files = [f"tests/test_{index:04}.py" for index in range(1000)]
    for place in range(0, 1000, 50):
        added = f"tests/test_{place:04}_added.py"
        after = before(sorted([*files, added]))
        assert {path: [near for near in after[path] if near != added] for path in files} == before(files)


@pytest.mark.feature("type-gate-one-context")
def test_a_new_error_in_a_file_the_borders_moved_is_still_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _border_tree(tmp_path)
    (head / "hooks/added.py").write_text("")
    with (head / "hooks/user.py").open("a") as user:
        user.write("wrong: str = 1\n")
    assert type_gate.main(["--tree", "--head", str(head)]) == 1
    out = capsys.readouterr().out
    assert "::error::hooks/user.py has 1 type errors, more than the 0 the base allows\n" in out
    assert out.startswith("hooks/user.py:5: ")


@pytest.mark.feature("type-gate-one-context")
def test_the_gate_checks_a_run_of_the_every_source_layout_through_its_last_graded_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _test_sources(tmp_path, 201)
    runs = _record_checks(monkeypatch, tmp_path)
    assert type_gate.measure(tmp_path, [files[150], files[30], files[130]]) == dict.fromkeys(
        [files[30], files[130], files[150]], 1
    )
    assert sorted(runs) == [files[:31], files[122:151]]


def _changed_sources(tmp_path: Path, count: int, changed: list[int], baseline: dict[str, int]) -> tuple[Path, Path]:
    names = [f"tests/test_{index:04}.py" for index in range(count)]
    base = _tree(tmp_path / "base", dict.fromkeys(names, ""), baseline)
    edits = {names[index]: "x = 1\n" for index in changed}
    return base, _tree(tmp_path / "head", {**dict.fromkeys(names, ""), **edits}, baseline)


@pytest.mark.feature("type-gate-reads-graded-sources-first")
def test_a_grade_with_no_source_above_its_record_reads_the_graded_sources_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    graded = [f"tests/test_{index:04}.py" for index in range(0, 402, 2)]
    base, head = _changed_sources(tmp_path, 402, list(range(0, 402, 2)), dict.fromkeys(graded, 1))
    runs = _record_checks(monkeypatch, head)
    assert _grade(base, head, capsys) == (0, "201 type errors in 201 files, 201 allowed, 0 errors\n")
    assert sorted(runs) == [graded[:200], graded[200:]]


@pytest.mark.feature("type-gate-reads-graded-sources-first")
def test_a_source_above_its_record_is_counted_in_its_run_and_alone_before_it_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held, above = "tests/test_0030.py", "tests/test_0150.py"
    base, head = _changed_sources(tmp_path, 201, [30, 150], {held: 1})
    runs = _record_checks(monkeypatch, head)
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"::error::{above} has 1 type errors, more than the 0 the base allows\n" in out
    assert f"::error::{held}" not in out
    [layout] = [run for run in type_gate.runs(type_gate.sources(head)) if above in run]
    assert runs == [[held, above], layout[: layout.index(above) + 1], [above]]


@pytest.mark.feature("type-gate-reads-graded-sources-first")
@pytest.mark.parametrize("clean", ["in its run", "alone"])
def test_a_source_above_its_record_only_beside_the_other_graded_ones_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], clean: str
) -> None:
    above = "tests/test_0150.py"
    base, head = _changed_sources(tmp_path, 201, [30, 150], {})

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        checked = command[command.index("--pythonpath") + 2 :]
        way = "alone" if checked == [above] else "beside" if "tests/test_0149.py" not in checked else "in its run"
        errors = [{"file": str(head / above), "severity": "error"}] if way != clean else []
        report = {"generalDiagnostics": errors, "summary": {"filesAnalyzed": len(checked)}}
        return subprocess.CompletedProcess(command, 1, json.dumps(report), "")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    assert _grade(base, head, capsys) == (0, "0 type errors in 0 files, 0 allowed, 0 errors\n")


@pytest.mark.feature("type-gate-one-context")
def test_the_gate_checks_four_runs_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_TYPE_WORKERS", raising=False)
    monkeypatch.setattr(type_gate.os, "sched_getaffinity", lambda _pid: set(range(16)), raising=False)
    monkeypatch.setattr(type_gate.os, "getloadavg", lambda: (0.0, 0.0, 0.0), raising=False)
    monkeypatch.setattr(type_gate, "memory_left_mb", lambda: None)
    _test_sources(tmp_path, 600)
    barrier = threading.Barrier(4, timeout=5)
    lock = threading.Lock()
    active = peak = calls = 0
    limits = []
    executor = type_gate.ThreadPoolExecutor

    def pool(max_workers: int | None = None) -> type_gate.ThreadPoolExecutor:
        limits.append(max_workers)
        return executor(max_workers)

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal active, peak, calls
        with lock:
            active += 1
            calls += 1
            peak = max(peak, active)
        barrier.wait()
        with lock:
            active -= 1
        report = {"generalDiagnostics": [], "summary": {"filesAnalyzed": 1}}
        return subprocess.CompletedProcess(command, 0, json.dumps(report), "")

    monkeypatch.setattr(type_gate, "ThreadPoolExecutor", pool)
    monkeypatch.setattr(type_gate.subprocess, "run", run)
    assert type_gate.measure(tmp_path) == {}
    assert limits == [4]
    assert (peak, calls) == (4, 8)


def test_measuring_a_path_the_head_has_no_source_for_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _tree(tmp_path, {"hooks/a.py": ""})
    runs = _record_checks(monkeypatch, head)
    with pytest.raises(type_gate.GradeError) as refused:
        type_gate.measure(head, ["hooks/a.py", "hooks/gone.py", "docs/notes.py"])
    assert str(refused.value) == "the head has no source docs/notes.py, hooks/gone.py to measure"
    assert runs == []


def _peak(monkeypatch: pytest.MonkeyPatch, kib: int) -> None:
    def getrusage(who: int) -> SimpleNamespace:
        assert who == resource.RUSAGE_CHILDREN
        return SimpleNamespace(ru_maxrss=kib)

    monkeypatch.setattr(resource, "getrusage", getrusage)


@pytest.mark.feature("type-gate-repeatable-counts")
def test_a_checker_peak_at_the_line_where_basedpyright_empties_its_type_cache_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _tree(tmp_path, {})
    _fake_checker(monkeypatch, [])
    _peak(monkeypatch, 4493897)
    with pytest.raises(type_gate.GradeError) as refused:
        type_gate.measure(head)
    assert str(refused.value) == (
        "basedpyright peaked at 4388 MB of resident memory, at or past the 4388 MB where it empties its type cache "
        "and can count other errors on another runner; lower the type gate's sources per run"
    )


@pytest.mark.feature("type-gate-repeatable-counts")
def test_a_checker_peak_under_the_line_where_basedpyright_empties_its_type_cache_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _tree(tmp_path, {})
    _fake_checker(monkeypatch, [{"file": str(head / "hooks/__init__.py"), "severity": "error"}])
    _peak(monkeypatch, 4493896)
    assert type_gate.measure(head) == {"hooks/__init__.py": 1}


@pytest.mark.parametrize(
    "returncode,stdout,message",
    [
        (1, "not json", "basedpyright printed no report: crash"),
        (0, '{"generalDiagnostics": [], "summary": {"filesAnalyzed": 0}}', "basedpyright analysed no files"),
    ],
)
def test_a_checker_run_without_a_usable_report_is_red(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stdout: str,
    message: str,
) -> None:
    base = _tree(tmp_path / "base", {}, {})
    head = _tree(tmp_path / "head", {"hooks/planted.py": WELL_TYPED}, {})

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, f"basedpyright {type_gate.BASEDPYRIGHT_VERSION}\n", "")
        return subprocess.CompletedProcess(command, returncode, stdout, "crash\n")

    monkeypatch.setattr(type_gate.subprocess, "run", run)
    assert _grade(base, head, capsys) == (1, f"::error::{message}\n")


def test_the_parser_reads_paths_and_defaults_the_head_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    args = type_gate.build_parser().parse_args(["--base", "b"])
    assert (args.base, args.head) == (Path("b"), Path.cwd())


@pytest.mark.feature("independent-ci-records")
def test_type_records_load_and_refresh_without_rewriting_the_shared_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path, {"hooks/a.py": WELL_TYPED}, {})
    records = root / "tests/type-baseline"
    (records / "hooks").mkdir(parents=True)
    (records / "hooks/a.py.json").write_text("2\n")
    (records / "hooks/untouched.py.json").write_text("1\n")
    assert type_gate.load(root) == {"hooks/a.py": 2, "hooks/untouched.py": 1}
    monkeypatch.setattr(type_gate, "measure", lambda _: {"hooks/a.py": 1, "hooks/untouched.py": 1})
    type_gate.write(root)
    assert (root / type_gate.BASELINE).read_text() == "{}"
    assert (records / "hooks/a.py.json").read_text() == "1\n"
    assert type_gate.load(root) == {"hooks/a.py": 1, "hooks/untouched.py": 1}


def test_type_record_duplicate_and_invalid_counts_are_refused(tmp_path: Path) -> None:
    root = _tree(tmp_path, {}, {"hooks/a.py": 1})
    record = root / "tests/type-baseline/hooks/a.py.json"
    record.parent.mkdir(parents=True)
    record.write_text("1")
    with pytest.raises(ValueError, match="duplicate"):
        type_gate.load(root)
    (root / type_gate.BASELINE).write_text("{}")
    for invalid in ("-1", "true", '"one"', "{}"):
        record.write_text(invalid)
        with pytest.raises(ValueError, match="count"):
            type_gate.load(root)


def test_type_refresh_preserves_disjoint_legacy_and_fragment_owners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path, {}, {"hooks/a.py": 2})
    record = root / "tests/type-baseline/hooks/b.py.json"
    record.parent.mkdir(parents=True)
    record.write_text("2\n")
    monkeypatch.setattr(type_gate, "measure", lambda _: {"hooks/a.py": 1, "hooks/b.py": 1})
    type_gate.write(root)
    assert json.loads((root / type_gate.BASELINE).read_text()) == {"hooks/a.py": 1}
    assert not (record.parent / "a.py.json").exists()
    assert type_gate.load(root) == {"hooks/a.py": 1, "hooks/b.py": 1}
    monkeypatch.setattr(type_gate, "measure", lambda _: {})
    type_gate.write(root)
    assert type_gate.load(root) == {}


def test_type_refresh_writes_exact_records_and_drops_stale_and_duplicate_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path, {}, {"hooks/a.py": 2, "hooks/gone.py": 1})
    records = root / "tests/type-baseline"
    (records / "hooks").mkdir(parents=True)
    (records / "hooks/a.py.json").write_text("2\n")
    (records / "hooks/b.py.json").write_text("5\n")
    (records / "hooks/old.py.json").write_text("4\n")
    os.utime(records / "hooks/b.py.json", ns=(1_000_000_000, 1_000_000_000))
    measured = {"hooks/a.py": 1, "hooks/b.py": 5, "pkg/deep/c.py": 3}
    monkeypatch.setattr(type_gate, "measure", lambda _: measured)
    type_gate.write(root)
    assert (root / type_gate.BASELINE).read_text() == '{\n  "hooks/a.py": 1\n}\n'
    assert sorted(path.relative_to(records).as_posix() for path in records.rglob("*.json")) == [
        "hooks/b.py.json",
        "pkg/deep/c.py.json",
    ]
    assert (records / "hooks/b.py.json").read_text() == "5\n"
    assert (records / "hooks/b.py.json").stat().st_mtime_ns == 1_000_000_000
    assert (records / "pkg/deep/c.py.json").read_text() == "3\n"
    measured["hooks/b.py"] = 4
    type_gate.write(root)
    assert (records / "hooks/b.py.json").read_text() == "4\n"
    assert type_gate.load(root) == {"hooks/a.py": 1, "hooks/b.py": 4, "pkg/deep/c.py": 3}


def test_type_records_accept_a_zero_count_and_refuse_a_non_python_source(tmp_path: Path) -> None:
    root = _tree(tmp_path, {}, {})
    records = root / "tests/type-baseline/hooks"
    records.mkdir(parents=True)
    (records / "a.py.json").write_text("0\n")
    assert type_gate.load(root) == {"hooks/a.py": 0}
    (records / "a.txt.json").write_text("1\n")
    with pytest.raises(ValueError, match="invalid type count"):
        type_gate.load(root)


@pytest.mark.parametrize("order", [("left", "right"), ("right", "left")])
@pytest.mark.feature("independent-ci-records")
def test_independent_source_branches_merge_their_records_in_either_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str]
) -> None:
    root = _tree(tmp_path, {"hooks/a.py": "COUNT = 2\n", "hooks/b.py": "COUNT = 2\n"}, {})
    records = root / "tests/type-baseline/hooks"
    records.mkdir(parents=True)
    for source in ("a", "b"):
        (records / f"{source}.py.json").write_text("2\n")
    map_path = root / "feature-map.json"
    map_path.write_text(json.dumps({"features": [], "fragments": True}))
    for source in ("a", "b"):
        path = feature_map.entry_path(map_path, source)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"id": source, "behaviour": "before"}))

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True).stdout

    def measured(tree: Path) -> dict[str, int]:
        return {
            f"hooks/{source}.py": int((tree / f"hooks/{source}.py").read_text().split()[-1]) for source in ("a", "b")
        }

    monkeypatch.setattr(type_gate, "measure", measured)
    git("init", "-b", "base")
    git("config", "user.name", "CI record proof")
    git("config", "user.email", "ci-record-proof@example.invalid")
    git("add", ".")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD").strip()
    for branch, source in (("left", "a"), ("right", "b")):
        git("checkout", "-b", branch, base)
        (root / f"hooks/{source}.py").write_text("COUNT = 1\n")
        type_gate.write(root)
        feature_map.entry_path(map_path, source).write_text(json.dumps({"id": source, "behaviour": "after"}))
        assert map_path.read_text() == json.dumps({"features": [], "fragments": True})
        assert (root / type_gate.BASELINE).read_text() == "{}"
        git("add", ".")
        git("commit", "-m", branch)
    git("checkout", order[0])
    output = git("merge", "--no-edit", order[1])
    assert "CONFLICT" not in output
    assert type_gate.load(root) == {"hooks/a.py": 1, "hooks/b.py": 1}
    assert type_gate.grade({"hooks/a.py": 2, "hooks/b.py": 2}, measured(root), type_gate.load(root)) == []
    assert {entry["id"]: entry["behaviour"] for entry in feature_map.load(map_path)["features"]} == {
        "a": "after",
        "b": "after",
    }
    print(f"independent record merge {order[0]} then {order[1]}: clean, both type and feature changes retained")
