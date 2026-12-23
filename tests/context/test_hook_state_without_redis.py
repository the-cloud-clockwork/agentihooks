"""With no Redis address a hook reads what an earlier hook process of its session recorded."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.unit

CALL = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "npm test"}}
FAILS = f"""
from hooks.context.retry_breaker import on_post_tool_result
on_post_tool_result({ {**CALL, "error": "boom"} })
"""
SUCCEEDS = f"""
from hooks.context.retry_breaker import on_post_tool_result
on_post_tool_result({ {**CALL, "tool_response": "fine"} })
"""
CHECKS = f"""
from hooks.context.retry_breaker import check_hard_block
from hooks.hook_manager import BlockAction
try:
    check_hard_block({CALL})
    print("allowed")
except BlockAction:
    print("blocked")
"""
ENDS = """
from hooks.context.retry_breaker import clear_session_state
clear_session_state("s1")
"""


def hook(home: Path, code: str) -> str:
    """The last line one new process prints after it ran code, with no Redis address in its environment."""
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH") if name in os.environ}
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={
            **kept,
            "HOME": str(home),
            "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
            "RETRY_BREAKER_MAX": "2",
            "RETRY_BREAKER_HARD_MAX": "2",
        },
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return (done.stdout.strip().splitlines() or [""])[-1]


@pytest.mark.feature("hook-state-without-redis")
def test_the_retry_breaker_counts_failures_of_separate_hook_processes(tmp_path: Path) -> None:
    hook(tmp_path, FAILS)
    assert hook(tmp_path, CHECKS) == "allowed"
    hook(tmp_path, FAILS)
    assert hook(tmp_path, CHECKS) == "blocked"
    assert hook(tmp_path, CHECKS) == "allowed"


@pytest.mark.feature("hook-state-without-redis")
@pytest.mark.parametrize("cleared", [SUCCEEDS, ENDS])
def test_a_success_or_the_session_end_clears_the_kept_count(tmp_path: Path, cleared: str) -> None:
    hook(tmp_path, FAILS)
    hook(tmp_path, cleared)
    hook(tmp_path, FAILS)
    assert hook(tmp_path, CHECKS) == "allowed"


@pytest.mark.feature("hook-state-without-redis")
def test_the_token_monitor_reads_the_last_count_and_warns_once_per_level(tmp_path: Path) -> None:
    monitor = "from hooks.observability import token_monitor as monitor\n"
    hook(tmp_path, monitor + "monitor.persist_token_metrics('s1', {'used': 1200, 'fill_pct': 6.0})")
    assert hook(tmp_path, monitor + "print(monitor._get_previous_used('s1'))") == "1200.0"

    warned = [
        hook(tmp_path, monitor + f"print(monitor.should_warn_context({fill}, 's1'))") for fill in (65, 66, 85, 65)
    ]
    assert warned == ["(True, 'warning')", "(False, '')", "(True, 'critical')", "(False, '')"]


@pytest.mark.feature("hook-state-without-redis")
def test_the_context_audit_adds_up_the_output_of_separate_hook_processes(tmp_path: Path) -> None:
    audit = "from hooks.observability import context_audit as audit\n"
    hook(tmp_path, audit + "audit.record_tool_usage('s1', 'Read', 10)")
    hook(tmp_path, audit + "audit.record_tool_usage('s1', 'Read', 5)")
    assert hook(tmp_path, audit + "print(audit.get_audit_summary('s1'))") == "{'Read': 15}"
    assert hook(tmp_path, audit + "print(audit.get_audit_summary('s2'))") == "{}"
    hook(tmp_path, audit + "audit.clear_session_audit('s1')")
    assert hook(tmp_path, audit + "print(audit.get_audit_summary('s1'))") == "{}"
