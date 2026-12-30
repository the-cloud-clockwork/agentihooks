import json
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import operator_mode
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("quick-worker-questions-declined")
def test_quick_worker_question_check_is_registered_and_holds() -> None:
    assert "quick-worker-questions" in fresh_proof.CHECKS
    assert fresh_proof.CHECKS["quick-worker-questions"]()


def _decline(_payload: dict[str, Any]) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "Elicitation", "action": "decline"}}))


@pytest.mark.feature("quick-worker-questions-declined")
@pytest.mark.parametrize("route", ("question", "elicitation"))
@pytest.mark.parametrize("blocked", (False, True))
def test_quick_worker_question_check_rejects_an_open_worker_or_a_blocked_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, blocked: bool
) -> None:
    check = import_module("scripts.feature_checks.quick_worker_questions")
    if route == "question":
        monkeypatch.setattr(operator_mode, "question_block", lambda *_args: "denied" if blocked else "")
    else:
        monkeypatch.setattr(hook_manager, "on_elicitation", _decline if blocked else lambda _payload: None)
    assert check.probe(tmp_path) is False
