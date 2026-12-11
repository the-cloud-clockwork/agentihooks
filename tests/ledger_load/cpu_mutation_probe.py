import json
import os
import subprocess
from pathlib import Path

import pytest
import tomlkit

from scripts.ci_mutation import runner
from scripts.ci_mutation.scope import changed_lines


def test_load_cpu_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[2]
    target = "tests/ledger_load/gate.py"
    output = Path(os.environ["PROOF_REPORT_DIR"]) / "load-cpu-mutation"
    diff = subprocess.check_output(
        ["git", "diff", "--unified=0", "10b85d60ac4fa158de703c40a68770113e71b25e", "HEAD", "--", target],
        cwd=root,
        text=True,
    )
    lines = changed_lines(diff)
    assert lines, "the CPU grading implementation must change before its mutation proof can pass"
    prepare = runner.prepare_workspace

    def prepare_load(work_root: Path, work: Path, paths: list[str], tests: list[str]) -> None:
        prepare(work_root, work, paths, tests)
        config = work / "pyproject.toml"
        project = tomlkit.parse(config.read_text())
        project["tool"]["mutmut"]["source_paths"].append(target)
        project["tool"]["mutmut"]["also_copy"].append(".semgrepignore")
        (work / ".semgrepignore").write_text((work_root / ".semgrepignore").read_text())
        config.write_text(tomlkit.dumps(project))

    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setattr(runner, "prepare_workspace", prepare_load)
    monkeypatch.setattr(runner, "select_tests", lambda *args: ["tests/ledger_load/test_gate.py"])
    report = runner.run_gate(root, {target: lines}, output, 600)
    print(json.dumps(report), flush=True)
    assert report["not_mutated"] == []
    assert len(report["files"]) == 1
    counts = report["files"][0]["counts"]
    assert counts.get("killed", 0) > 0
    assert not report["failed"]
