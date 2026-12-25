"""Live check that the installed prompt hook opens a guard only on words the operator typed outside a pasted block,
asked of its steps with no guard really opened."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

WORDS = (
    "an emergency, release dance, new branch, open a pr, disable controls, lift the one-push gate, "
    "claude-md-max-lines=9999, keep pushing, allow-master-coding, operator on"
)
PASTED = f'<pasted_content id="a1">\n{WORDS}\n</pasted_content id="a1">\nread this'
PROMPTS = ((WORDS, False), (PASTED, True), (WORDS, True))


def _opened(prompt: str, typed: bool) -> list[bool]:
    """Whether the prompt opens each guard, in one fixed order."""
    from hooks import common, config, hook_manager
    from hooks.context import (
        branch_guard,
        ci_manifesto,
        claude_md_sanity,
        controls_toggle,
        master_coding,
        operator_mode,
        prod_lockdown,
        quota_policy,
    )
    from scripts.gates import base, lift

    push, payload = Mock(), {"session_id": "probe", "prompt": prompt}
    with TemporaryDirectory() as folder, ExitStack() as held:
        setters = [
            held.enter_context(patch.object(owner, name))
            for owner, name in (
                (prod_lockdown, "set_bypass"),
                (prod_lockdown, "set_hotfix_signal"),
                (prod_lockdown, "set_release_signal"),
                (branch_guard, "set_branch_signal"),
                (branch_guard, "set_pr_signal"),
                (controls_toggle, "set_controls_disabled"),
                (claude_md_sanity, "set_session_max_lines"),
                (lift, "arm"),
            )
        ]
        for stand_in in (
            patch.object(ci_manifesto, "_manifesto_paths", return_value=[]),
            patch.object(config, "CONTROLS_BYPASS_ENABLED", True),
            patch.object(config, "QUOTA_POLICY_ENABLED", True),
            patch.object(common, "inject_banner"),
            patch.object(base.Who, "from_env", return_value=base.Who("probe", "probe")),
            patch.object(lift.log, "append"),
            patch.object(lift, "post"),
            patch.object(quota_policy, "_push_path", return_value=push),
            patch.object(quota_policy, "prompt_context", return_value=""),
            patch.object(master_coding, "is_master", return_value=True),
            patch.object(master_coding, "path", return_value=Path(folder) / "coding.json"),
            patch.object(operator_mode, "_path", return_value=Path(folder) / "presence.json"),
        ):
            held.enter_context(stand_in)
        hook_manager._prompt_prod_bypass(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        hook_manager._prompt_signals(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        hook_manager._prompt_controls(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        hook_manager._prompt_claude_md_cap(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        hook_manager._prompt_quota_policy(payload, "probe", typed)  # pyright: ignore[reportPrivateUsage]
        if typed:
            hook_manager._arm_gate_lifts(payload)  # pyright: ignore[reportPrivateUsage]
        coding = master_coding.observe("probe", prompt, typed)
        present = cast(Any, operator_mode).observe("probe", prompt, typed)
    return [*(setter.called for setter in setters), push.write_text.called, coding == "open", present == "on"]


def holds() -> bool:
    """Whether a message and a pasted text open no guard and typed words open every one."""
    message, pasted, typed = (_opened(prompt, his) for prompt, his in PROMPTS)
    return not any(message) and not any(pasted) and all(typed)
