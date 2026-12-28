import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.feature("front-door-token-rule-protected")
@pytest.mark.skipif(shutil.which("semgrep") is None, reason="runs in the Semgrep feature job")
def test_front_door_token_rule_rejects_fallbacks(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    rules = root / ".semgrep" / "features"
    rule = tmp_path / "front-door-login.yml"
    fixture = tmp_path / "front-door-login.test.py"
    shutil.copyfile(rules / rule.name, rule)
    shutil.copyfile(rules / fixture.name, fixture)

    checked = subprocess.run(
        ["semgrep", "--metrics", "off", "--test", "--strict", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr

    scanned = subprocess.run(
        [
            "semgrep",
            "scan",
            "--config",
            str(rule),
            "--json",
            "--strict",
            "--metrics",
            "off",
            "--disable-version-check",
            "--no-git-ignore",
            "--no-rewrite-rule-ids",
            "--jobs",
            "1",
            str(fixture),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert scanned.returncode == 0, scanned.stdout + scanned.stderr
    report = json.loads(scanned.stdout)
    assert report["errors"] == []
    reported = {
        result["start"]["line"] for result in report["results"] if result["check_id"] == "feature-front-door-no-token"
    }
    fallbacks = {
        node.lineno
        for function in ast.walk(ast.parse(fixture.read_text()))
        if isinstance(function, ast.FunctionDef) and function.name == "launch_claude"
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "launch_token"
    }
    assert len(fallbacks) == 4, "the fixture must retain forced, expired and drained login fallbacks"
    assert fallbacks <= reported, f"front door token fallback escaped Semgrep at lines {sorted(fallbacks - reported)}"
