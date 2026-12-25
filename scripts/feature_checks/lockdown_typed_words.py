"""Live check that the installed prompt hook lifts the production lockdown only on words the operator typed outside a
pasted block, asked of its two steps with no lift really set."""

from unittest.mock import Mock, patch

PASTED = '<pasted_content id="a1">\nan emergency\n</pasted_content id="a1">\nread this'
PROMPTS = (("an emergency", False), (PASTED, True), ("an emergency", True))


def _lifts(prompt: str, typed: bool) -> tuple[bool, bool]:
    """Whether the prompt sets the five minute lift and whether it sets the hotfix signal."""
    from hooks import hook_manager
    from hooks.context import branch_guard, ci_manifesto, prod_lockdown

    bypass, hotfix, payload = Mock(), Mock(), {"session_id": "probe", "prompt": prompt}
    with (
        patch.object(prod_lockdown, "set_bypass", bypass),
        patch.object(prod_lockdown, "set_hotfix_signal", hotfix),
        patch.object(prod_lockdown, "set_release_signal"),
        patch.object(branch_guard, "set_branch_signal"),
        patch.object(branch_guard, "set_pr_signal"),
        patch.object(ci_manifesto, "_manifesto_paths", return_value=[]),
    ):
        hook_manager._prompt_prod_bypass(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        hook_manager._prompt_signals(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
    return bypass.called, hotfix.called


def closed() -> bool:
    """Whether a message and a pasted text leave both lifts unset and typed words set both."""
    return [_lifts(prompt, typed) for prompt, typed in PROMPTS] == [(False, False), (False, False), (True, True)]
