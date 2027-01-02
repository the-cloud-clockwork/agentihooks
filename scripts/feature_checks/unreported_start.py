"""Live check that the controller keeps an agent another hive started while its launch report has no answer."""


def kept() -> bool:
    """Whether the home of such an agent is left unjudged while hooks it lost still count as a difference."""
    from scripts.swarm import live_binding
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("probe", "eng", "probe", state="working", launched_at=1, hive="another-hive")
    facts = {"harness": "codex", "profile": "engineer", "model": "gpt", "effort": "high", "account": "team"}
    facts = {**facts, "home": "/another-hive/codex", "hooks": True}
    filled = live_binding.fill(agent, facts)
    return live_binding.compare(filled, facts) == {} and list(
        live_binding.compare(filled, {**facts, "hooks": False})
    ) == ["hooks"]
