import ast
from pathlib import Path

import pytest
import yaml

from tests.features import front_door_token_rule as probe


@pytest.mark.feature("front-door-token-rule-protected")
def test_the_fixture_refuses_every_token_of_the_front_door_seat() -> None:
    source = probe.FIXTURE.read_text()
    lines = source.splitlines()
    tokens = probe.seat_tokens(source)
    assert [found for found in tokens if lines[found[2] - 2].strip() != f"# ruleid: {probe.RULE_ID}"] == []
    assert {function for function, _, _ in tokens} == probe.SEAT
    assert {token for _, token, _ in tokens} == {
        "launch_token",
        "login.launch_token",
        "AH_CC_TOKEN_worker",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_API_KEY",
    }


@pytest.mark.feature("front-door-token-rule-protected")
def test_the_fixture_covers_the_fallback_of_every_refused_login() -> None:
    launches = {line for _, token, line in probe.seat_tokens(probe.FIXTURE.read_text()) if "launch_token" in token}
    refused = {
        ast.unparse(branch.test)
        for branch in ast.walk(ast.parse(probe.FIXTURE.read_text()))
        if isinstance(branch, ast.If) and branch.body[0].lineno in launches
    }
    assert refused == {
        "forced",
        "front",
        "front and str(exc) == native_login.EXPIRED",
        "front and login.drained_or_held(exc)",
        "forced or (front and str(exc) == native_login.EXPIRED)",
        "forced or (front and (str(exc) == native_login.EXPIRED or login.drained_or_held(exc)))",
    }


@pytest.mark.feature("front-door-token-rule-protected")
def test_the_semgrep_feature_job_runs_the_rule_over_its_fixture() -> None:
    workflow = yaml.safe_load((probe.ROOT / ".github/workflows/semgrep.yml").read_text())
    commands = [
        line for step in workflow["jobs"]["feature-tests"]["steps"] for line in step.get("run", "").splitlines()
    ]
    script = Path(probe.__file__).relative_to(probe.ROOT).as_posix()
    assert f"python -m pytest -q --noconftest {script}" in commands
