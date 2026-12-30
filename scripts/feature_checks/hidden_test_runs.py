"""Live check that the installed guard against local test runs refuses a runner in each form that hides it and a direct
type checker run, and still passes the commands that only look like one. The commands are only classified, never run."""

import os
from unittest import mock

PASSED = (
    'eval "$(agentihooks accounts env)"',
    "ls tests | xargs grep -l pytest",
    "R=pytest; grep -rn $R docs",
    "curl -fsSL https://example.com/install.sh | sh",
    "python3 -m coverage combine a.data",
    "git log \\\n  --grep pytest",
    "git log --grep basedpyright -- scripts/type_gate.py",
    "python3 -m scripts.ci_prepush",
)
REFUSED = (
    "eval 'pytest -q'",
    "ls tests | xargs pytest",
    "R=pytest; $R -q",
    "echo 'pytest -q' | bash",
    "coverage run -m pytest",
    "python3 \\\n  -m pytest",
    "uvx basedpyright hooks",
    "python3 -m scripts.type_gate --tree",
    "python3 scripts/type_gate.py --tree",
    "python3 -c 'import scripts.type_gate as gate; gate.main()'",
)


def _refused(command: str) -> bool:
    from hooks.context import local_test_guard
    from hooks.hook_manager import BlockAction

    try:
        local_test_guard.check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction:
        return True
    return False


def refused() -> bool:
    """Whether the guard refuses each hidden run and passes each look alike, with local runs not opted in."""
    from hooks.context.local_test_guard import ALLOW_LOCAL_TEST_RUN_ENV

    with mock.patch.dict(os.environ, {ALLOW_LOCAL_TEST_RUN_ENV: "false"}):
        return all(map(_refused, REFUSED)) and not any(map(_refused, PASSED))
