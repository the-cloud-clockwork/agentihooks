import os
from contextlib import ExitStack
from functools import partial
from unittest.mock import patch

from scripts.swarm import naming


def check() -> bool:
    from hooks import config, hook_manager
    from hooks.context import branch_guard, broadcast, enforcement, prod_lockdown
    from hooks.lifecycle import helpers
    from hooks.targets import normalizer

    parent = naming.build("engineer", "a1b2c3", 1)
    child = naming.build("engineer", "a1b2c3", 2)
    clears = (
        (branch_guard, "clear_branch_signal"),
        (branch_guard, "clear_pr_signal"),
        (prod_lockdown, "clear_bypass"),
        (prod_lockdown, "clear_release_signal"),
    )
    records: dict[str, set[str]] = {}

    def clear(identity: str, key: str) -> None:
        records[key].discard(identity)

    with ExitStack() as stack:
        for module, name in clears:
            stack.enter_context(patch.object(module, name, side_effect=partial(clear, key=name)))
        for module, name in (
            (helpers, "end"),
            (enforcement, "forget_sub_agent"),
            (broadcast, "end_sub_agent"),
            (hook_manager, "log"),
        ):
            stack.enter_context(patch.object(module, name))
        stack.enter_context(patch.object(config, "BRAIN_WRITER_ENABLED", False))
        for name in ("codex_rollout_path", "copilot_events_path"):
            stack.enter_context(patch.object(normalizer, name, return_value=""))
        for target in ("claude", "codex", "copilot"):
            with patch.dict(os.environ, {"AGENTIHOOKS_TARGET": target, "AGENTIHOOKS_COPILOT_EVENT": "subagentStop"}):
                for agent in (None, "", child):
                    records = {name: {parent, child} for _, name in clears}
                    payload = (
                        {"sessionId": parent}
                        if target == "copilot"
                        else {"session_id": parent, "hook_event_name": "SubagentStop"}
                    )
                    if agent is not None:
                        payload["agentId" if target == "copilot" else "agent_id"] = agent
                    hook_manager.on_subagent_stop(normalizer.normalize_payload(payload))
                    expected = {parent} if agent else {parent, child}
                    if any(record != expected for record in records.values()):
                        return False
    return True
