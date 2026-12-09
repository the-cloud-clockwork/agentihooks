import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import coverage
import pytest
import yaml

OBSERVER = """import json, os, sys, traceback
from pathlib import Path
class Observe:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"scripts", "scripts.gh_config"}:
            module = sys.modules.get("coverage")
            active = module is not None and module.Coverage.current() is not None
            row = {"module": fullname, "pid": os.getpid(), "tracing": active,
                   "stack": [{"file": frame.filename, "function": frame.name}
                             for frame in traceback.extract_stack()]}
            with Path(os.environ["IMPORT_PROBE_RECORD"] + str(os.getpid()) + ".jsonl").open("a") as stream:
                stream.write(json.dumps(row) + "\\n")
        return None
sys.meta_path.insert(0, Observe())
"""


@pytest.mark.parametrize("variant", ["base", "head", "head_without_evidence", "fix", "mutant"])
def test_import_startup(tmp_path: Path, variant: str) -> None:
    root = Path(__file__).resolve().parents[1]
    ref = "50d46b91ad079f7cb48a3c35d5cff0eda7ecf266"
    if variant == "base":
        ref += "^"
    elif variant in {"fix", "mutant"}:
        ref = "HEAD"
    tree = tmp_path / "tree"
    tree.mkdir()
    archive = subprocess.run(["git", "archive", ref], cwd=root, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        source.extractall(tree, filter="data")
    if variant == "mutant":
        adapter = tree / "tests/ci_leg_evidence.py"
        adapter.write_text("from scripts import ci_leg_evidence\n" + adapter.read_text())
    observer = tmp_path / "observer"
    observer.mkdir()
    (observer / "sitecustomize.py").write_text(OBSERVER)
    case = tree / "tests/coverage_import_case.py"
    case.write_text("def test_import():\n    import scripts.gh_config\n    scripts.gh_config.pin({})\n")
    workflow = yaml.safe_load((tree / ".github/workflows/test.yml").read_text())
    step = next(item for item in workflow["jobs"]["unit"]["steps"] if item.get("name") == "Run tests")
    evidence = "-p scripts.ci_leg_evidence" in step["run"] and variant != "head_without_evidence"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_"))
        and key not in {"GH_TOKEN", "GITHUB_TOKEN", "CI_QUEUE_TOKEN", "GITHUB_API_TOKEN", "CI_API_TOKEN"}
    }
    env.update(PYTHONPATH=f"{observer}{os.pathsep}{tree}", IMPORT_PROBE_RECORD=str(tmp_path / "import-"))
    command = [
        sys.executable,
        "-c",
        "import sys, pytest; sys.exit(pytest.main(sys.argv[1:]))",
        "tests/coverage_import_case.py",
        "-v",
        "-n",
        "2",
        "--dist",
        "loadgroup",
        "--cov=hooks",
        "--cov=scripts",
        "--cov-report=",
        f"--cov-config={tree}/.github/coverage/coverage.ini",
        "--cov-context=test",
        "-p",
        "tests.browser_coverage",
        "-p",
        "tests.dep_inputs",
        "-p",
        "tests.pass_record",
        "-p",
        "tests.flake_ledger",
        "-p",
        "tests.cpu_record",
        "--cpu-path",
        "cpu.json",
        "-p",
        "no:anyio",
        "-p",
        "no:xdist.looponfail",
        "-p",
        "no:legacypath",
        "-p",
        "no:doctest",
        "-p",
        "no:pastebin",
        "-p",
        "no:junitxml",
    ]
    if evidence:
        command.extend(["-p", "scripts.ci_leg_evidence"])
    elif variant in {"fix", "mutant"}:
        command.extend(
            [
                "-p",
                "tests.ci_leg_evidence",
                "tests/tick/steps/test_master_loop.py::test_a_pass_without_tools_returns_no_actions",
            ]
        )
    if variant == "mutant":
        command.append(
            "tests/test_plugin_imports.py::test_no_preparse_plugin_imports_a_hooks_or_scripts_module_when_it_loads"
        )
    result = subprocess.run(command, cwd=tree, env=env, capture_output=True, text=True, timeout=180)
    rows = [json.loads(line) for path in tmp_path.glob("import-*.jsonl") for line in path.read_text().splitlines()]
    data = coverage.Coverage(data_file=str(tree / ".coverage"))
    data.load()
    measured = {
        name: data.get_data().lines(name)
        for name in ("scripts/__init__.py", "scripts/gh_config.py", "scripts/tick/steps/master_loop.py")
    }
    report = {
        "variant": variant,
        "revision": ref,
        "evidence_plugin": evidence,
        "imports": rows,
        "lines": measured,
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }
    destination = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    destination.mkdir(parents=True, exist_ok=True)
    (destination / f"import-{variant}.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report), flush=True)
    if variant == "mutant":
        assert result.returncode == 1, result.stdout + result.stderr
        assert "test_no_preparse_plugin_imports_a_hooks_or_scripts_module_when_it_loads" in result.stdout
        assert "scripts.gh_config" in result.stdout
        return
    assert result.returncode == 0, result.stdout + result.stderr
    imports = [row for row in rows if row["module"] == "scripts"]
    assert len(imports) >= 3
    assert all(row["tracing"] is not evidence for row in imports)
    expected = {1, 2, 3, 4, 6, 8, 14, 21}
    assert (expected <= set(measured["scripts/gh_config.py"] or [])) is not evidence
    if variant == "fix":
        assert {1, 3, 5, 6} <= set(measured["scripts/__init__.py"] or [])
        assert 25 in (data.get_data().lines("scripts/tick/steps/master_loop.py") or [])
