import subprocess
import tomllib
from pathlib import Path

import pytest

from scripts.ci_mutation.plan import touches_code
from scripts.ci_mutation.runner import prepare_workspace
from scripts.ci_mutation.scope import discover_changes, select_tests


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_coverage_consumers_are_discovered_and_planned(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q", "-b", "dev")
    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@example.com")
    source = tmp_path / ".github/coverage/proxy.py"
    source.parent.mkdir(parents=True)
    source.write_text("def timeout():\n    return 30\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    source.write_text("def timeout():\n    return 600\n")
    git("add", ".")
    git("commit", "-qm", "head")
    assert discover_changes(tmp_path, [base], "HEAD") == {".github/coverage/proxy.py": {2}}
    assert touches_code(tmp_path, base, "HEAD")


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_proxy_dynamic_loader_tests_are_selected() -> None:
    root = Path(__file__).resolve().parents[1]
    assert "tests/test_sonar_coverage.py" in select_tests(root, Path(".github/coverage/proxy.py"))


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_loader_selection_excludes_unrelated_coverage_consumers_and_ordinary_paths(tmp_path: Path) -> None:
    from scripts.ci_mutation.scope import reaching_tests

    dynamic = tmp_path / "tests/test_dynamic_loader.py"
    other = tmp_path / "tests/test_other_loader.py"
    unrelated = tmp_path / "tests/test_unrelated.py"
    texts = {
        dynamic: 'source = ".github/coverage/proxy.py"',
        other: 'source = ".github/coverage/summary.py"',
        unrelated: "pass",
    }
    assert reaching_tests(tmp_path, Path(".github/coverage/proxy.py"), False, texts) == ["tests/test_dynamic_loader.py"]
    assert reaching_tests(tmp_path, Path("scripts/worker.py"), False, {dynamic: 'source = "scripts/worker.py"'}) == []


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_mutation_workspace_registers_the_real_coverage_consumers(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    source = root / ".github/coverage/proxy.py"
    source.parent.mkdir(parents=True)
    source.write_text("def timeout():\n    return 600\n")
    work = tmp_path / "work"
    work.mkdir()
    prepare_workspace(root, work, [".github/coverage/proxy.py"], [])
    config = tomllib.loads((work / "pyproject.toml").read_text())["tool"]["mutmut"]
    assert ".github/coverage/" in config["source_paths"]
    assert config["only_mutate"] == [".github/coverage/proxy.py"]
    assert (work / ".github/coverage/proxy.py").read_text() == source.read_text()


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_real_proxy_mutants_run_against_existing_timeout_assertions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast
    import json
    import os

    from scripts.ci_mutation.runner import run_gate
    from tests.test_ci_mutation_selection import _gate_tree

    root = Path(__file__).resolve().parents[1]
    _gate_tree(tmp_path, monkeypatch)
    name = ".github/coverage/proxy.py"
    source = (root / name).read_text()
    proxy = tmp_path / name
    proxy.parent.mkdir(parents=True)
    proxy.write_text(source)
    tests = (root / "tests/test_ci_sonar_retry.py").read_text()
    kept = {
        "_proxy_module",
        "test_a_small_or_absent_body_keeps_the_upstream_timeout",
        "test_the_send_timeout_grows_with_the_body",
    }
    functions = [
        "\n".join(
            tests.splitlines()[
                min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)]) - 1 : node.end_lineno
            ]
        )
        for node in ast.parse(tests).body
        if isinstance(node, ast.FunctionDef) and node.name in kept
    ]
    (tmp_path / "tests/test_proxy.py").write_text(
        "import importlib.util\nfrom pathlib import Path\nimport pytest\n"
        "ROOT = Path(__file__).resolve().parents[1]\n\n" + "\n\n".join(function for function in functions if function)
    )
    line = next(index for index, text in enumerate(source.splitlines(), 1) if "return max(" in text)
    report = run_gate(tmp_path, {name: {line}}, tmp_path / "evidence", 120)
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "proxy-mutation.json").write_text(json.dumps(report, indent=2))
    assert report["not_mutated"] == [], "\n".join(path.read_text() for path in (tmp_path / "evidence").rglob("*.log"))
    assert report["failed"] is False, report
    counts = report["files"][0]["counts"]
    assert counts.get("killed", 0) > 0, report
    assert set(counts) == {"killed"}, report


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_mutated_proxy_keeps_its_loader_name_and_uses_source_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from typing import Any

    from mutmut.configuration import Config

    from scripts.ci_mutation.selection import selected_mutants

    monkeypatch.setattr(
        Config,
        "get",
        lambda: SimpleNamespace(do_not_mutate_patterns=[], source_paths=[], max_stack_depth=-1, use_setproctitle=False),
    )
    source = "def loader_name():\n    return __name__\n\ndef value(number):\n    return number + 1\n"
    generated, names = selected_mutants(".github/coverage/proxy.py", source, {5})
    assert names

    def loaded() -> dict[str, Any]:
        namespace = dict[str, Any](__name__="sonar_proxy")
        exec(compile(generated, "<proxy>", "exec"), namespace)
        assert namespace["loader_name"]() == "sonar_proxy"
        assert namespace["value"].__wrapped__.__module__ == ".github.coverage.proxy"
        return namespace

    monkeypatch.delenv("MUTANT_UNDER_TEST", raising=False)
    assert loaded()["value"](1) == 2
    for name in names:
        monkeypatch.setenv("MUTANT_UNDER_TEST", f".github.coverage.proxy.{name}")
        assert loaded()["value"](1) != 2


@pytest.mark.feature("coverage-proxy-mutation-discovery")
@pytest.mark.parametrize(
    "filename,identity", [("proxy", ".github.coverage.proxy"), ("proxyX", ".github.coverage.proxyX")]
)
def test_generated_class_methods_keep_source_identity_and_ordinary_methods(filename: str, identity: str) -> None:
    from typing import Any

    from scripts.ci_mutation.selection import source_identity

    source = (
        "class Worker:\n"
        "    def ordinary(self):\n"
        "        return __name__\n"
        "    def value__mutmut_1(self):\n"
        "        return 2\n"
        "    def value_orig(self):\n"
        "        return 1\n"
    )
    generated = source_identity(source, f".github/coverage/{filename}.py")
    namespace = dict[str, Any](__name__="sonar_proxy")
    exec(compile(generated, "<proxy>", "exec"), namespace)
    worker = namespace["Worker"]
    assert worker().ordinary() == "sonar_proxy"
    assert worker.ordinary.__module__ == "sonar_proxy"
    assert worker.value__mutmut_1.__module__ == identity
    assert worker.value_orig.__module__ == identity
    assert worker().value__mutmut_1() == 2
    assert worker().value_orig() == 1
