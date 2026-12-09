"""The checkpoint review trigger: the operator's typed checkpoint, alone on a line in the master pane, asks the
master to run the swarm-checkpoint skill: read the latest checkpoints, give a status report against the diff
since the last one, and record a new checkpoint for this interaction.

Checkpoints are the semantic or logical diff between master and operator interactions, so the operator can know
what changed since a last interaction or previous interactions and keep the mental thread of the progress.
"""

import re
from typing import Any

TRIGGER = re.compile(r"\A\s*checkpoint\s*\Z", re.IGNORECASE)
NOTICE = (
    "Checkpoint: run the swarm-checkpoint skill now. Read this seat's latest checkpoints, give the operator a "
    "status report against the diff since the last checkpoint, then record a new checkpoint for this "
    "interaction with agentihooks swarm <slug> checkpoint add."
)


def observe(session_id: str | None, prompt: str | None, typed: bool) -> str:
    """NOTICE when the operator's prompt is the sole word checkpoint in a master pane, else ''."""
    from hooks.context import master_coding

    if not (session_id and typed and master_coding.is_master(session_id)):
        return ""
    return NOTICE if TRIGGER.match(str(prompt)) else ""


def inject(payload: dict[str, Any], typed: bool) -> None:
    """The UserPromptSubmit step: observe the prompt and inject its NOTICE, catching every failure."""
    from hooks.common import inject_context, log  # pyright: ignore[reportUnknownVariableType]

    try:
        text = observe(payload.get("session_id"), payload.get("prompt"), typed)
        if text:
            inject_context(text, also_log=False, skip_compression=True, kind="alert")
    except Exception as e:
        log("checkpoint trigger failed", {"error": str(e)})
