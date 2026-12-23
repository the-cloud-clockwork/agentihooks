"""The hook caches that lived in Redis: a read is remembered across hook processes until a compaction, and a signal ends."""

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import branch_guard, claude_md_sanity, prod_lockdown
from tests.context.test_hook_state_without_redis import hook

pytestmark = pytest.mark.unit

SESSION = "s1"
REFUSED = """
from hooks.context.file_read_cache import check_and_block_redundant_read
from hooks.hook_manager import BlockAction
try:
    check_and_block_redundant_read({call})
    print("allowed")
except BlockAction:
    print("refused")
"""


def read_call(path: Path, agent_id: str = "") -> dict[str, object]:
    called = {"session_id": SESSION, "tool_name": "Read", "tool_input": {"file_path": str(path)}}
    return {**called, "agent_id": agent_id} if agent_id else called


def reads(home: Path, path: Path, agent_id: str = "") -> None:
    delivered = {"file": {"startLine": 1, "numLines": 2, "totalLines": 2}}
    call = {**read_call(path, agent_id), "tool_response": delivered}
    hook(home, f"from hooks.context.file_read_cache import mark_read_result\nmark_read_result({call})")


def reread(home: Path, path: Path, agent_id: str = "") -> str:
    return hook(home, REFUSED.replace("{call}", str(read_call(path, agent_id))))


@pytest.fixture
def text(tmp_path: Path) -> Path:
    path = tmp_path / "text.md"
    path.write_text("one\ntwo\n")
    return path


@pytest.mark.feature("hook-state-without-redis")
def test_a_read_is_refused_in_the_next_hook_process_until_the_file_changes(tmp_path: Path, text: Path) -> None:
    reads(tmp_path, text)
    assert reread(tmp_path, text) == "refused"
    assert reread(tmp_path, text, "scout") == "allowed"
    os.utime(text, (time.time() + 5, time.time() + 5))
    assert reread(tmp_path, text) == "allowed"


@pytest.mark.feature("hook-state-without-redis")
@pytest.mark.parametrize(
    "ends",
    [
        "from hooks.hook_manager import on_pre_compact\non_pre_compact({'session_id': 's1'})",
        "from hooks.context.file_read_cache import clear_session_cache\nclear_session_cache('s1')",
    ],
    ids=["compaction", "session-end"],
)
def test_a_compaction_and_the_session_end_let_the_session_and_its_sub_agents_read_again(
    tmp_path: Path, text: Path, ends: str
) -> None:
    for agent_id in ("", "scout"):
        reads(tmp_path, text, agent_id)
        assert reread(tmp_path, text, agent_id) == "refused"
    hook(tmp_path, ends)
    assert [reread(tmp_path, text, agent_id) for agent_id in ("", "scout")] == ["allowed", "allowed"]


@pytest.mark.feature("hook-state-without-redis")
def test_a_compaction_of_another_session_keeps_the_reads(tmp_path: Path, text: Path) -> None:
    reads(tmp_path, text)
    hook(tmp_path, "from hooks.hook_manager import on_pre_compact\non_pre_compact({'session_id': 's2'})")
    assert reread(tmp_path, text) == "refused"


def raised_limit(session_id: str) -> bool:
    return claude_md_sanity.get_max_lines(session_id) == 9000


def used_pr(session_id: str) -> bool:
    return branch_guard._get_pr_counter(session_id) == 1  # pyright: ignore[reportPrivateUsage]


@pytest.mark.feature("hook-state-without-redis")
@pytest.mark.parametrize(
    ("give", "held", "path", "life_s"),
    [
        (branch_guard.set_branch_signal, branch_guard._has_branch_signal, branch_guard._branch_signal_flag, 300),
        (branch_guard.set_pr_signal, branch_guard._has_pr_signal, branch_guard._pr_signal_flag, 14400),
        (branch_guard.increment_pr_counter, used_pr, branch_guard._pr_counter_flag, 14400),
        (prod_lockdown.set_bypass, prod_lockdown.is_bypass_active, prod_lockdown._flag_file, 300),
        (prod_lockdown.set_release_signal, prod_lockdown._has_release_signal, prod_lockdown._release_flag, 14400),
        (prod_lockdown.set_hotfix_signal, prod_lockdown._has_hotfix_signal, prod_lockdown._hotfix_flag, 14400),
        (
            lambda session_id: claude_md_sanity.set_session_max_lines(session_id, 9000),
            raised_limit,
            claude_md_sanity._limit_flag,
            86400,
        ),
    ],
    ids=["branch", "pull-request", "pull-request-count", "bypass", "release", "hotfix", "line-limit"],
)  # pyright: ignore[reportPrivateUsage]
def test_a_signal_ends_after_its_lifetime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    give: Callable[[str], object],
    held: Callable[[str], bool],
    path: Callable[[str], Path],
    life_s: int,
) -> None:
    monkeypatch.setattr(claude_md_sanity, "_LIMIT_DIR", tmp_path)
    give(SESSION)
    for age, expected in ((life_s - 30, True), (life_s + 1, False)):
        os.utime(path(SESSION), (time.time() - age, time.time() - age))
        assert held(SESSION) is expected
