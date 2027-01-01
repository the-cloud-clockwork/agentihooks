from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "command",
    [
        "echo 'agentihooks progress-email review-save repo --mail mail.json --report report.json'",
        "printf '%s' agentihooks progress-email review-save repo --mail mail.json --report report.json",
        "agentihooks progress-email review-save repo --mail mail.json --report report.json; echo done",
        "agentihooks progress-email review-save repo --mail $(echo mail.json) --report report.json",
        "python -c 'print(1)'",
    ],
)
@pytest.mark.feature("progress-email-review-gate")
def test_only_an_actual_unambiguous_review_command_can_issue_proof(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import progress_email_review

    def forbidden() -> Any:
        pytest.fail("a command mention or ambiguous shell command opened the store")

    monkeypatch.setattr(progress_email_review.swarm_store, "connect", forbidden)
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "parent", "agent_id": "child"}
    assert progress_email_review.pretool(payload) is None


@pytest.mark.feature("progress-email-review-gate")
def test_other_tools_do_not_issue_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import progress_email_review

    def forbidden() -> Any:
        pytest.fail("an unrelated tool opened the store")

    monkeypatch.setattr(progress_email_review.swarm_store, "connect", forbidden)
    assert progress_email_review.pretool({"tool_name": "Read", "session_id": "parent", "agent_id": "child"}) is None
