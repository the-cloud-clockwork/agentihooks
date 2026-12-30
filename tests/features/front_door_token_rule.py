"""Run the front door token rule with the Semgrep engine. The Semgrep workflow runs this file by name; the unit runners
hold no Semgrep, so its name keeps it out of their collection."""

import ast
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULE_ID = "feature-front-door-no-token"
RULE = ROOT / ".semgrep/features/front-door-login.yml"
FIXTURE = RULE.with_suffix(".test.py")
SEAT = {"_agent_command", "_front", "check", "launch_claude", "resume", "spawn"}
SEAT_MODULES = ("front_door_route", "init_agent", "routing/claude_ai", "swarm/runtime")
PRODUCTION = tuple(f"scripts/{name}.py" for name in SEAT_MODULES)
CREDENTIAL = re.compile(r"AH_CC_TOKEN|CLAUDE_CODE_OAUTH_TOKEN$|ANTHROPIC_API_KEY$")


def _token(node: ast.expr) -> str:
    if isinstance(node, ast.Call) and ast.unparse(node.func).rpartition(".")[2] == "launch_token":
        return ast.unparse(node.func)
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and CREDENTIAL.match(node.value):
        return node.value
    return ""


def seat_tokens(source: str) -> list[tuple[str, str, int]]:
    """Return the function, the token and the line of every token a front door seat function sets, passes or launches."""
    return [
        (function.name, token, node.lineno)
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef) and function.name in SEAT
        for node in ast.walk(function)
        if isinstance(node, ast.expr) and (token := _token(node))
    ]


def test_the_rule_reports_every_token_of_the_front_door_seat(tmp_path: Path) -> None:
    source = FIXTURE.read_text()
    for name in PRODUCTION:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(source)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    options = ["--strict", "--timeout", "30", "--metrics", "off", "--disable-version-check", "--jobs", "2", "--json"]
    done = subprocess.run(
        ["semgrep", "scan", *options, "--config", str(RULE), "scripts"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    report = json.loads(done.stdout)
    assert report["errors"] == []
    reported: dict[str, set[int]] = {name: set() for name in PRODUCTION}
    for finding in report["results"]:
        if finding["check_id"].endswith(RULE_ID):
            reported[finding["path"]].add(finding["start"]["line"])
    tokens = {line for _, _, line in seat_tokens(source)}
    wrong = {name: sorted(lines ^ tokens) for name, lines in reported.items()}
    assert wrong == {name: [] for name in PRODUCTION}, f"fixture lines the rule misses or reports wrongly: {wrong}"
