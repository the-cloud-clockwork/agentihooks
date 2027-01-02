"""Live check that the controller keeps an agent another hive started while its launch report has no answer."""

from importlib import import_module
from typing import Any


def kept() -> bool:
    """Whether the home of such an agent is left unjudged while hooks it lost still count as a difference."""
    from scripts.swarm.store import AgentRecord

    binding: Any = import_module("scripts.swarm.live_binding")
    agent = AgentRecord("probe", "eng", "probe", state="working", launched_at=1, hive="another-hive")
    launched = {"harness": "codex", "profile": "engineer", "model": "gpt", "effort": "high", "account": "team"}
    facts: dict[str, Any] = {**launched, "home": "/another-hive/codex", "hooks": True}
    filled = binding.fill(agent, facts)
    lost: dict[str, Any] = binding.compare(filled, {**facts, "hooks": False})
    return binding.compare(filled, facts) == {} and list(lost) == ["hooks"]
