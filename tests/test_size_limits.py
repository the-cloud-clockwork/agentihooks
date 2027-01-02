import ast
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from os import environ
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import size_limits
from scripts.feature_checks import size_scan_pool
from scripts.swarm import fresh_proof

_ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.unit

EIGHT_PARAMETERS = "def planted(a, b, c, d, e, f, g, h):\n    return a\n"
SEVEN_PARAMETERS = "def planted(a, b, c, d, e, f, g):\n    return a\n"


def _tree(root: Path, files: dict[str, str]) -> Path:
    (root / "tests").mkdir(parents=True)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-f", *files], check=True)
    return root


def _recorded(root: Path, files: dict[str, str]) -> Path:
    tree = _tree(root, files)
    assert size_limits.main(["--write", "--head", str(tree)]) == 0
    return tree


def _grade(base: Path, head: Path, capsys) -> tuple[int, str]:
    code = size_limits.main(["--base", str(base), "--head", str(head)])
    return code, capsys.readouterr().out


def test_the_grader_pins_the_ruff_the_tests_install():
    dev = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["dev"]
    assert f"ruff=={size_limits.RUFF_VERSION}" in dev


_INSTALL = re.compile(r"\b(?:pip3? install|pipx (?:install|run)|uv tool (?:install|run)|uvx)\b[^\n;&|]*")
_RUFF_SPEC = re.compile(r"(?<![\w./-])['\"]?(ruff(?![\w-])[^\s'\"]*)", re.IGNORECASE)


def _ruff_installs(steps: list) -> list[str]:
    specs = []
    for step in steps:
        if "ruff" in (step.get("uses") or ""):
            specs.append(step["uses"])
        run = (step.get("run") or "").replace("\\\n", " ")
        for command in _INSTALL.findall(run):
            specs += _RUFF_SPEC.findall(command)
    return specs


def test_every_workflow_installs_the_pinned_ruff():
    pinned = f"ruff=={size_limits.RUFF_VERSION}"
    installs = {}
    for path in sorted((_ROOT / ".github/workflows").glob("*.y*ml")):
        for name, job in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            installs[f"{path.name}:{name}"] = _ruff_installs(job.get("steps") or [])
    for path in sorted((_ROOT / ".github/actions").glob("*/action.y*ml")):
        installs[path.parent.name] = _ruff_installs(yaml.safe_load(path.read_text()).get("runs", {}).get("steps") or [])
    assert installs["test.yml:lint"] == [pinned]
    offenders = {where: specs for where, specs in installs.items() if set(specs) - {pinned}}
    assert not offenders


def test_a_planted_eight_parameter_function_is_red(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"pkg/mod.py": SEVEN_PARAMETERS})
    head = _recorded(tmp_path / "head", {"pkg/mod.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "1 units over a limit, 0 on the base allowlist, 1 errors" in out
    assert "pkg/mod.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


@pytest.mark.parametrize("folder", ["dist", ".venv", "venv", "site-packages", "node_modules", "ignored"])
def test_offenders_in_excluded_or_ignored_folders_are_graded(tmp_path, folder):
    tree = _tree(tmp_path, {f"{folder}/mod.py": EIGHT_PARAMETERS, ".gitignore": "ignored/\n"})
    assert size_limits.measure(tree) == {f"{folder}/mod.py::planted": {"PLR0913": 8}}


def test_a_python_script_without_an_extension_is_graded(tmp_path):
    tree = _tree(
        tmp_path,
        {
            "bin/tool": f"#!/usr/bin/env python3\n{EIGHT_PARAMETERS}",
            "bin/job": f"#!/usr/bin/env pypy3\n{EIGHT_PARAMETERS}",
            "gui.pyw": EIGHT_PARAMETERS,
            "stub.pyi": "x: int\n" * (size_limits.FILE_LINES + 1),
            "bin/run": "#!/bin/sh\n",
            "notes": "python notes\n",
            "bin/far": f"#!{' ' * 249}python\n{EIGHT_PARAMETERS}",
        },
    )
    assert size_limits.measure(tree) == {
        "bin/tool::planted": {"PLR0913": 8},
        "bin/job::planted": {"PLR0913": 8},
        "gui.pyw::planted": {"PLR0913": 8},
        "stub.pyi": {"file-lines": size_limits.FILE_LINES + 1},
    }


def test_a_tracked_file_missing_from_the_tree_is_red(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"mod.py": SEVEN_PARAMETERS})
    head = _recorded(tmp_path / "head", {"mod.py": SEVEN_PARAMETERS, "gone.py": SEVEN_PARAMETERS})
    (head / "gone.py").unlink()
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "gone.py" in out


def test_config_and_noqa_in_the_graded_tree_hide_nothing(tmp_path):
    tree = _tree(
        tmp_path,
        {
            "mod.py": "def planted(a, b, c, d, e, f, g, h):  # noqa: PLR0913\n    return a\n",
            "pyproject.toml": (
                '[tool.ruff]\nexclude = ["mod.py"]\n[tool.ruff.lint.pylint]\nmax-args = 20\n'
                '[tool.ruff.lint.per-file-ignores]\n"mod.py" = ["PLR0913"]\n'
            ),
        },
    )
    assert size_limits.measure(tree) == {"mod.py::planted": {"PLR0913": 8}}


def test_a_ruff_module_in_the_graded_tree_does_not_shadow_ruff(tmp_path):
    tree = _tree(tmp_path, {"mod.py": EIGHT_PARAMETERS, "ruff.py": "print('[]')\n"})
    assert size_limits.measure(tree) == {"mod.py::planted": {"PLR0913": 8}}


def test_a_second_definition_of_an_allowlisted_name_is_a_new_unit(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"mod.py": EIGHT_PARAMETERS})
    twice = (
        "if True:\n    def planted(a, b, c, d, e, f, g, h): ...\nelse:\n    def planted(a, b, c, d, e, f, g, h): ...\n"
    )
    head = _recorded(tmp_path / "head", {"mod.py": twice})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "mod.py::planted#2 breaks PLR0913 at 8" in out


def test_an_allowlisted_unit_may_stay_but_not_grow(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"mod.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"mod.py": EIGHT_PARAMETERS.replace("h)", "h, i)")})
    code, out = _grade(base, base, capsys)
    assert code == 0, out
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "mod.py::planted grew on PLR0913 from 8 to 9" in out


def test_a_shrunk_unit_must_be_recorded(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"mod.py": EIGHT_PARAMETERS})
    head = _tree(tmp_path / "head", {"mod.py": SEVEN_PARAMETERS})
    (head / size_limits.ALLOWLIST).write_text((base / size_limits.ALLOWLIST).read_text())
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "differs from the head's measurement" in out
    size_limits.main(["--write", "--head", str(head)])
    assert _grade(base, head, capsys)[0] == 0
    assert size_limits.load(head) == {}


def test_a_pull_request_cannot_allowlist_its_own_offender(tmp_path, capsys):
    base = _recorded(tmp_path / "base", {"mod.py": SEVEN_PARAMETERS})
    head = _recorded(tmp_path / "head", {"mod.py": EIGHT_PARAMETERS})
    assert size_limits.load(head) == {"mod.py::planted": {"PLR0913": 8}}
    assert _grade(base, head, capsys)[0] == 1


def test_a_unit_moved_to_another_file_keeps_its_allowance(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"old.py": "VALUE = 1\n", "new.py": EIGHT_PARAMETERS})
    assert size_limits.load(head) == {"new.py::planted": {"PLR0913": 8}}
    code, out = _grade(base, head, capsys)
    assert code == 0, out


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_unit_lifted_out_of_register_keeps_only_its_existing_allowance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], asynchronous: bool
) -> None:
    from textwrap import indent

    nested = "def register():\n" + indent(EIGHT_PARAMETERS, "    ")
    base = _recorded(tmp_path / "base", {"tools.py": nested})
    lifted = ("async " if asynchronous else "") + EIGHT_PARAMETERS
    head = _recorded(tmp_path / "head", {"tools.py": lifted})
    code, out = _grade(base, head, capsys)
    assert code == 0, out


@pytest.mark.parametrize("case", ["kept", "renamed", "ambiguous", "copied", "grown"])
def test_a_lift_cannot_create_or_grow_an_allowance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    from textwrap import indent

    nested = "def register():\n" + indent(EIGHT_PARAMETERS, "    ")
    sources = {"tools.py": nested}
    if case == "ambiguous":
        sources["other.py"] = nested
    base = _recorded(tmp_path / "base", sources)
    lifted = EIGHT_PARAMETERS
    if case == "renamed":
        lifted = lifted.replace("planted", "unrelated")
    if case == "grown":
        lifted = lifted.replace("h)", "h, i)")
    files = {"tools.py": lifted}
    if case == "kept":
        files["tools.py"] += nested
    if case == "copied":
        files["copy.py"] = lifted
    head = _recorded(tmp_path / "head", files)
    code, out = _grade(base, head, capsys)
    assert code == 1, out
    assert "not on the base allowlist" in out or "grew on" in out


def test_a_moved_unit_that_grows_is_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def branching(count: int) -> str:
        checks = "".join(f"    if a == {n}:\n        return {n}\n" for n in range(count))
        return f"def planted(a, b, c, d, e, f, g, h):\n{checks}    return b\n"

    base = _recorded(tmp_path / "base", {"old.py": branching(13)})
    head = _recorded(tmp_path / "head", {"old.py": "VALUE = 1\n", "new.py": branching(14)})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "new.py::planted grew on PLR0912 from 13 to 14" in out
    assert "not on the base allowlist" not in out


def test_a_unit_the_old_file_still_holds_is_a_new_unit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"old.py": SEVEN_PARAMETERS, "new.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "new.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


def test_one_moved_allowance_covers_one_unit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    files = {"old.py": "VALUE = 1\n", "a.py": EIGHT_PARAMETERS, "b.py": EIGHT_PARAMETERS}
    head = _recorded(tmp_path / "head", files)
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "a.py::planted" not in out
    assert "b.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


def test_a_moved_unit_needs_one_matching_base_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS, "other.py": EIGHT_PARAMETERS})
    files = {"old.py": "VALUE = 1\n", "other.py": "VALUE = 2\n", "new.py": EIGHT_PARAMETERS}
    head = _recorded(tmp_path / "head", files)
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "new.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


def test_a_move_needs_both_trees_and_a_unit_name(tmp_path: Path) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"old.py": "VALUE = 1\n", "new.py": EIGHT_PARAMETERS})
    allowed = {"old.py::planted": {"PLR0913": 8}}
    assert size_limits.moved_from("new.py::planted", allowed, {}, (base, head)) == "old.py::planted"
    assert size_limits.moved_from("new.py::planted", allowed, {}, None) == ""
    assert size_limits.moved_from("new.py", allowed, {}, (base, head)) == ""
    twice = {**allowed, "older.py::planted": {"PLR0913": 8}}
    (base / "older.py").write_text(EIGHT_PARAMETERS)
    assert size_limits.moved_from("new.py::planted", twice, {}, (base, head)) == ""


def test_the_parameters_of_a_unit_list_every_slot_in_order(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "mod.py").write_text("def planted(a, /, b, *rest, c, **more):\n    return a\n" + EIGHT_PARAMETERS)
    assert size_limits._parameters(tree, "mod.py::planted") == ("a", "b", "rest", "c", "more")
    assert size_limits._parameters(tree, "mod.py::planted#2") == ("a", "b", "c", "d", "e", "f", "g", "h", "", "")


@pytest.mark.parametrize(("old", "new"), [("odd::old.py", "new.py"), ("old.py", "odd::new.py")])
def test_a_unit_moved_across_a_path_holding_the_separator_keeps_its_allowance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], old: str, new: str
) -> None:
    base = _recorded(tmp_path / "base", {old: EIGHT_PARAMETERS})
    assert size_limits.load(base) == {f"{old}::planted": {"PLR0913": 8}}
    head = _recorded(tmp_path / "head", {new: EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 0, out


def test_a_deleted_unit_of_another_name_is_no_source_of_a_move(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = EIGHT_PARAMETERS.replace("planted", "other")
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS, "other.py": other})
    head = _recorded(tmp_path / "head", {"new.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 0, out


def test_a_unit_moved_out_of_a_deleted_file_keeps_its_allowance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"new.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 0, out


def test_a_deleted_unit_recreated_with_other_parameters_is_a_new_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    recreated = "def planted(s, t, u, v, w, x, y, z):\n    return s\n"
    head = _recorded(tmp_path / "head", {"old.py": "VALUE = 1\n", "new.py": recreated})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "new.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


def test_a_copy_beside_an_original_still_over_the_limit_is_a_new_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _recorded(tmp_path / "base", {"old.py": EIGHT_PARAMETERS})
    head = _recorded(tmp_path / "head", {"old.py": EIGHT_PARAMETERS, "new.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "new.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out
    assert "old.py::planted" not in out


def test_an_unreadable_old_file_counts_as_no_longer_holding_the_unit(tmp_path: Path) -> None:
    head = tmp_path / "head"
    head.mkdir()
    (head / "broken.py").write_bytes(b"def planted(:\n\xff\n")
    assert size_limits._parameters(head, "broken.py::planted") is None
    assert size_limits._parameters(head, "missing.py::planted") is None


def test_a_base_without_an_allowlist_is_red(tmp_path, capsys):
    base = _tree(tmp_path / "base", {"mod.py": SEVEN_PARAMETERS})
    head = _recorded(tmp_path / "head", {"mod.py": EIGHT_PARAMETERS})
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert "the base has no tests/SIZE_ALLOWLIST.json" in out


def _function(name: str, lines: int) -> str:
    return f"def {name}():\n" + "".join(f"    x{i} = {i}\n" for i in range(lines - 1))


def test_function_and_file_lengths_over_the_limit_are_measured(tmp_path):
    tree = _tree(
        tmp_path,
        {
            "long.py": "class Holder:\n"
            + "".join(f"    {line}\n" for line in _function("method", size_limits.FUNCTION_LINES + 1).splitlines()),
            "fits.py": _function("method", size_limits.FUNCTION_LINES),
            "big.py": "x = 1\n" * (size_limits.FILE_LINES + 1),
            "full.py": "x = 1\n" * size_limits.FILE_LINES,
        },
    )
    assert size_limits.measure(tree) == {
        "long.py::Holder.method": {"function-lines": size_limits.FUNCTION_LINES + 1},
        "big.py": {"file-lines": size_limits.FILE_LINES + 1},
    }


def test_a_short_file_that_does_not_parse_cannot_grade(tmp_path: Path) -> None:
    tree = _tree(tmp_path, {"mod.py": "def broken(:\n"})
    with pytest.raises(SyntaxError):
        size_limits.measure(tree)


@pytest.mark.skipif(sys.version_info >= (3, 14), reason="unparenthesized except groups parse from Python 3.14")
def test_a_short_file_newer_than_the_interpreter_cannot_grade(tmp_path: Path) -> None:
    tree = _tree(tmp_path, {"mod.py": "try:\n    pass\nexcept ValueError, TypeError:\n    pass\n"})
    with pytest.raises(SyntaxError):
        size_limits.measure(tree)


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
def test_the_parser_preserves_definitions_in_every_statement_container() -> None:
    source = """@decorator(lambda: 0)
def outer(value: int = 1) -> None:
    if value:
        def repeated():
            pass
    else:
        async def repeated():
            pass
    try:
        class Nested:
            def method(self):
                pass
    except Exception:
        def rescued():
            pass
    with lock:
        def guarded():
            pass
    match value:
        case _:
            def matched():
                pass
"""
    assert size_limits.functions(source) == {
        2: ("outer", 21),
        4: ("outer.repeated", 2),
        7: ("outer.repeated#2", 2),
        11: ("outer.Nested.method", 2),
        14: ("outer.rescued", 2),
        17: ("outer.guarded", 2),
        21: ("outer.matched", 2),
    }


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
def test_the_parser_does_not_walk_expression_subtrees(monkeypatch: pytest.MonkeyPatch) -> None:
    real = ast.iter_child_nodes
    expressions = []

    def statement_children(node: ast.AST) -> Iterator[ast.AST]:
        if isinstance(node, ast.expr):
            expressions.append(type(node).__name__)
        return real(node)

    monkeypatch.setattr(ast, "iter_child_nodes", statement_children)
    source = "@decorator(lambda: 0)\ndef method(value: int = 1) -> int:\n    return sum(x * x for x in range(value))\n"
    assert size_limits.functions(source) == {2: ("method", 2)}
    assert expressions == []


def test_a_short_file_is_not_parsed_unless_ruff_reports_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    parsed = []
    real = size_limits.functions
    monkeypatch.setattr(size_limits, "ProcessPoolExecutor", _SerialPool)
    monkeypatch.setattr(size_limits, "functions", lambda source: parsed.append(source) or real(source))
    long = _function("method", size_limits.FUNCTION_LINES + 1)
    fits = _function("method", size_limits.FUNCTION_LINES)
    files = {"short.py": SEVEN_PARAMETERS, "fits.py": fits, "hit.py": EIGHT_PARAMETERS, "long.py": long}
    tree = _tree(tmp_path, files)
    assert size_limits.measure(tree) == {
        "hit.py::planted": {"PLR0913": 8},
        "long.py::method": {"function-lines": size_limits.FUNCTION_LINES + 1},
    }
    assert sorted(parsed) == sorted([EIGHT_PARAMETERS, long])


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
def test_the_scan_reads_each_source_once_and_parses_each_needed_source_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = _function("planted", size_limits.FUNCTION_LINES + 1).replace(
        "def planted():", "def planted(a, b, c, d, e, f, g, h):"
    )
    tree = _tree(tmp_path, {"short.py": SEVEN_PARAMETERS, "long.py": long})
    reads: dict[Path, int] = {}
    parses: list[str] = []
    read_text = Path.read_text
    parse = ast.parse

    def read(path: Path, *args: Any, **kwargs: Any) -> str:
        reads[path] = reads.get(path, 0) + 1
        return read_text(path, *args, **kwargs)

    def parsed(source: str, *args: Any, **kwargs: Any) -> ast.AST:
        parses.append(source)
        return parse(source, *args, **kwargs)

    monkeypatch.setattr(size_limits, "ProcessPoolExecutor", _SerialPool)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(ast, "parse", parsed)
    measured = size_limits.measure(tree)
    assert measured == {"long.py::planted": {"function-lines": 301, "PLR0913": 8}}
    assert size_limits.grade({}, measured, {}) == [
        "long.py::planted breaks PLR0913 at 8; it is not on the base allowlist",
        "long.py::planted breaks function-lines at 301; it is not on the base allowlist",
        "tests/SIZE_ALLOWLIST.json differs from the head's measurement; run python -m scripts.size_limits --write",
    ]
    assert parses == [long]
    assert reads == {tree / "short.py": 1, tree / "long.py": 1}


@pytest.mark.feature("size-measure-pool-children-start-fresh")
def test_the_measure_pool_starts_its_children_with_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    real = size_limits.ProcessPoolExecutor

    def recording(**options: Any) -> Any:
        started.append(options["mp_context"].get_start_method())
        return real(**options)

    monkeypatch.setattr(size_limits, "ProcessPoolExecutor", recording)
    long = _function("method", size_limits.FUNCTION_LINES + 1)
    tree = _tree(tmp_path, {"long.py": long})
    assert size_limits.measure(tree) == {"long.py::method": {"function-lines": size_limits.FUNCTION_LINES + 1}}
    assert started == ["spawn"]


@pytest.mark.feature("size-measure-pool-holds-four")
def test_the_measure_pool_holds_four_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[int | None] = []
    real = size_limits.ProcessPoolExecutor

    def recording(**options: Any) -> Any:
        held.append(options.get("max_workers"))
        return real(**options)

    monkeypatch.setattr(size_limits, "ProcessPoolExecutor", recording)
    long = _function("method", size_limits.FUNCTION_LINES + 1)
    tree = _tree(tmp_path, {"long.py": long})
    assert size_limits.measure(tree) == {"long.py::method": {"function-lines": size_limits.FUNCTION_LINES + 1}}
    assert held == [4]


@pytest.mark.feature("size-measure-pool-holds-four")
def test_the_fresh_check_of_the_scan_fails_once_its_pool_has_no_size(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["size-scan-four-processes"] is size_scan_pool.held
    assert size_scan_pool.held()
    monkeypatch.setattr(size_limits, "PARSERS", None)
    assert not size_scan_pool.held()


class _SerialPool:
    def __init__(self, **_: object) -> None:
        pass

    def __enter__(self) -> "_SerialPool":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def map(self, fn: Callable[[str], dict], items: list[str]) -> Iterator[dict]:
        return map(fn, items)


def test_the_allowlist_is_written_sorted_one_space_indented(tmp_path):
    tree = _recorded(tmp_path, {"big.py": "x = 1\n" * (size_limits.FILE_LINES + 1), "a.py": EIGHT_PARAMETERS})
    assert (tree / size_limits.ALLOWLIST).read_text() == (
        '{\n "a.py::planted": {\n  "PLR0913": 8\n },\n "big.py": {\n  "file-lines": 3001\n }\n}\n'
    )


def test_the_head_defaults_to_the_working_directory(tmp_path, monkeypatch):
    tree = _tree(tmp_path, {"mod.py": EIGHT_PARAMETERS})
    monkeypatch.chdir(tree)
    assert size_limits.main(["--write"]) == 0
    assert size_limits.load(tree) == {"mod.py::planted": {"PLR0913": 8}}


def test_grading_without_a_base_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit):
        size_limits.main(["--head", str(tmp_path)])
    assert capsys.readouterr().err.endswith(": error: grading needs --base\n")


def test_the_retired_bootstrap_flag_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit):
        size_limits.main(["--bootstrap", "--head", str(tmp_path)])
    assert capsys.readouterr().err.endswith(": error: unrecognized arguments: --bootstrap\n")


def test_a_tree_outside_git_or_without_python_cannot_be_graded(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(size_limits.GradeError, match=f"^git ls-files failed in {re.escape(str(plain))}: fatal"):
        size_limits.files(plain)
    empty = _tree(tmp_path / "empty", {"README.md": "text\n"})
    with pytest.raises(size_limits.GradeError, match=f"^no tracked Python files under {re.escape(str(empty))}$"):
        size_limits.files(empty)


def _fake_ruff(tmp_path: Path, monkeypatch, script: str) -> None:
    fake = tmp_path / "fake_ruff.py"
    fake.write_text(script)
    monkeypatch.setattr(size_limits, "_RUFF", (size_limits.sys.executable, str(fake)))


def test_a_failing_ruff_cannot_grade(tmp_path, monkeypatch):
    tree = _tree(tmp_path / "tree", {"mod.py": SEVEN_PARAMETERS})
    _fake_ruff(tmp_path, monkeypatch, "import sys\nsys.stderr.write('boom\\n')\nsys.exit(3)\n")
    with pytest.raises(size_limits.GradeError, match="^ruff exited 3: boom$"):
        size_limits.measure(tree)


@pytest.mark.parametrize(
    ("name", "code", "row", "message"),
    [
        ("mod.py", "E999", 1, "unknown (8 > 7)"),
        ("mod.py", "PLR0913", 1, "no measured value"),
        ("mod.py", "PLR0913", 9, "Too many arguments (8 > 7)"),
        ("other.py", "PLR0913", 1, "Too many arguments (8 > 7)"),
    ],
)
def test_a_ruff_hit_off_a_known_function_cannot_grade(tmp_path, monkeypatch, name, code, row, message):
    tree = _tree(tmp_path / "tree", {"mod.py": SEVEN_PARAMETERS}).resolve()
    hit = {"code": code, "filename": str(tree / name), "location": {"row": row}, "message": message}
    _fake_ruff(tmp_path, monkeypatch, f"import json\nprint(json.dumps([{hit!r}]))\n")
    with pytest.raises(size_limits.GradeError) as raised:
        size_limits.measure(tree)
    assert str(raised.value) == f"cannot grade {tree / name}:{row}: {code} {message}"


def test_the_grader_reads_the_installed_ruff_version():
    assert size_limits._ruff_version() == size_limits.RUFF_VERSION


@pytest.mark.parametrize(("version", "shown"), [("0.0.1", "0.0.1"), ("", "none")])
def test_the_grader_refuses_another_ruff_version(tmp_path, capsys, monkeypatch, version, shown):
    monkeypatch.setattr(size_limits, "_ruff_version", lambda: version)
    assert size_limits.main(["--write", "--head", str(_tree(tmp_path, {"mod.py": SEVEN_PARAMETERS}))]) == 1
    assert f"needs ruff {size_limits.RUFF_VERSION}, found {shown}, so it cannot grade" in capsys.readouterr().out


def test_size_runs_in_lint_graded_by_the_base_with_the_pinned_ruff() -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    job = jobs["lint"]
    assert "size" not in jobs
    assert job["needs"] in (["admission"], ["admission", "lab-authority"])
    assert "lint" in jobs["gate-required"]["needs"]
    steps = {step.get("name"): step for step in job["steps"]}
    install, base = steps["Install ruff"], steps["Check out the base revision"]
    grader, grade = steps["Check out the protected grader"], steps["Hold the size and complexity limits"]
    assert (
        install["run"]
        == f"python -m pip install --constraint .github/ci-tools/lint-tools.lock ruff=={size_limits.RUFF_VERSION}"
    )
    assert base["run"] == 'git worktree add --detach "$RUNNER_TEMP/base" "$(git merge-base "$BASE" HEAD)"'
    assert grader["run"] == (
        'git worktree add --detach "$RUNNER_TEMP/grader" "$(git -C "$RUNNER_TEMP/base" rev-parse HEAD)"'
    )
    assert "env" not in grader
    assert grade["if"] == "${{ !cancelled() }}"
    assert grade["run"] == (
        'if [[ -f "$RUNNER_TEMP/grader/scripts/size_limits.py" ]]; then\n'
        '  cd "$RUNNER_TEMP/grader"\n'
        '  python -m scripts.size_limits --base "$RUNNER_TEMP/base" --head "$GITHUB_WORKSPACE"\n'
        "else\n"
        '  echo "::error::dev carries no scripts/size_limits.py, so nothing trusted can grade."\n'
        "  exit 1\n"
        "fi\n"
    )


def test_size_refuses_a_dev_without_its_grader(tmp_path):
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint"]["steps"]
    grade = next(step for step in steps if step.get("name") == "Hold the size and complexity limits")
    (tmp_path / "grader").mkdir()
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), GITHUB_WORKSPACE=str(tmp_path))
    result = subprocess.run(["bash", "-e", "-c", grade["run"]], env=env, capture_output=True, text=True)
    assert result.returncode == 1
    assert "dev carries no scripts/size_limits.py, so nothing trusted can grade." in result.stdout


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
def test_the_checked_out_tree_holds_the_size_limits() -> None:
    tree = _ROOT
    if tree.name == "mutants":
        tree = Path(environ.get("MUTATION_STATS_ROOT") or environ["GITHUB_WORKSPACE"])
    recorded = size_limits.load(tree)
    assert size_limits.grade(recorded or {}, size_limits.measure(tree), recorded) == []
