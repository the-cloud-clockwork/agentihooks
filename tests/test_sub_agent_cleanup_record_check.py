from typing import Any
from unittest.mock import Mock

import pytest

from hooks import hook_manager
from hooks.targets import normalizer
from scripts.swarm import fresh_proof

CHECK = "sub-agent-cleanup-record"


@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_fresh_cleanup_check_passes() -> None:
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.parametrize("fault", ["keeps_child", "clears_parent", "loses_copilot_identity"])
@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_fresh_cleanup_check_detects_broken_lifecycle(fault: str, monkeypatch: pytest.MonkeyPatch) -> None:
    stop = hook_manager.on_subagent_stop
    normalize = normalizer.normalize_payload

    def clear_parent(payload: dict[str, Any]) -> None:
        stop({**payload, "agent_id": payload.get("agent_id") or payload["session_id"]})

    def lose_identity(payload: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize(payload)
        if "agentId" in payload:
            normalized.pop("agent_id", None)
        return normalized

    if fault == "keeps_child":
        monkeypatch.setattr(hook_manager, "on_subagent_stop", Mock())
    elif fault == "clears_parent":
        monkeypatch.setattr(hook_manager, "on_subagent_stop", clear_parent)
    else:
        monkeypatch.setattr(normalizer, "normalize_payload", lose_identity)

    assert fresh_proof.CHECKS[CHECK]() is False
