"""Live check that a session gets the whole note on automated prompts once, again after a compaction, and one short line
otherwise, asked of the installed hook over a state home of its own."""

import contextlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SESSION = "probe-automated-note"
WHOLE = "a session cron, scheduled task, nudge or swarm delivery fired this"
SHORT = "Automated prompt, not the operator: act on it, write nothing to the operator."


def sent_once() -> bool:
    """Whether the whole note comes with the first automated prompt that left the hook and the first one after a
    compaction, the short line with the next one, and neither with a prompt the operator typed."""
    from hooks import config, hook_manager
    from hooks.context import operator_mode
    from hooks.targets import emitter

    manager, presence = cast(Any, hook_manager), cast(Any, operator_mode)

    def said(prompt: str, typed: bool = False) -> tuple[bool, bool]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            manager._operator_mode({"session_id": SESSION, "prompt": prompt}, typed)
            emitter.flush("UserPromptSubmit")
        return WHOLE in out.getvalue(), SHORT in out.getvalue()

    whole, short, neither = (True, False), (False, True), (False, False)
    with TemporaryDirectory() as folder:
        worker = {
            "AGENTIHOOKS_HOME": folder,
            "LEDGER_DIR": folder,
            "AGENTIHOOKS_SWARM": "probe",
            "AGENTIHOOKS_AGENT_NAME": "engineer@probe",
        }
        with (
            patch.dict(os.environ, worker),
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
            patch.multiple(emitter, _forced=True, _plain=True, _buffer=[], _told=[]),
        ):
            typed = said("Why is it slow?", True)
            manager._operator_mode({"session_id": SESSION, "prompt": "nudge"}, False)
            emitter.drain()
            told = [said("nudge"), said("nudge"), said("operator on", True), said("nudge")]
            presence.reset({"session_id": SESSION, "source": "compact"})
            compacted = [said("Go on", True), said("nudge"), said("nudge")]
    return typed == neither and told == [whole, short, neither, short] and compacted == [neither, whole, short]
