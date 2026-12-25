"""Live check that the installed guard against local test runs reads a quoted message as text and still refuses every
form of a real run. The commands are only classified, never run."""

import os
from unittest import mock

MESSAGE = 'his words: "Every 6 hours, it\'s going to run"; pytest -q; `pytest`'
PASSED = (
    f"agentihooks cron add --tz CET \"$(cat <<'E'\n{MESSAGE}\nE\n)\" | cut -c1-400; agentihooks cron list",
    "agentihooks cron add ';' pytest",
)
REFUSED = (
    "pytest -q",
    "bash -c 'pytest -q'",
    "env T=1 pytest -q",
    "T=1 pytest -q",
    "cat x | pytest -q",
    "bash <<'E'\npytest -q\nE",
    'agentihooks cron add "$(pytest -q)"',
    f"agentihooks cron add \"$(cat <<'E'\n{MESSAGE}\nE\n)\"; mutmut run",
)


def _refused(command: str) -> bool:
    from hooks.context import local_test_guard
    from hooks.hook_manager import BlockAction

    try:
        local_test_guard.check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction:
        return True
    return False


def read_as_text() -> bool:
    """Whether the guard passes each message and refuses each real run, with local runs not opted in."""
    from hooks.context.local_test_guard import ALLOW_LOCAL_TEST_RUN_ENV

    with mock.patch.dict(os.environ, {ALLOW_LOCAL_TEST_RUN_ENV: "false"}):
        return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
