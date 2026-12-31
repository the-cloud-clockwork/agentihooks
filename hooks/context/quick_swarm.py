"""The quick swarm block a quick swarm member receives, once at its start and once after each compaction, and the times
the operator's grace of a quick master reads."""

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

STATE_DIR = "quick_refocus"


def refocus(session_id: str, event: str, environ: Mapping[str, str] | None = None) -> str:
    """The quick swarm block on the member's first prompt or tool call and once after each compaction; a master that
    runs no Session Root Cron is told to set it with the block."""
    from hooks.context import quick_root_cron
    from scripts.quick import member, paths, seeds

    env = os.environ if environ is None else environ
    found = (member.bind(env, session_id) or member.find(env)) if session_id else None
    if found is None:
        return ""
    path = paths.home(env) / STATE_DIR / f"{session_id}.json"
    state = paths.read_object(path)
    due = not state.get("delivered") or (event == "compact" and state.get("last") != "compact")
    if state.get("last") != event or due:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"delivered": True, "last": event}))
    if not due:
        return ""
    return "\n".join(filter(None, [seeds.block(found), quick_root_cron.block(found, session_id, env)]))


def grace(moment: str, payload: Mapping[str, Any]) -> None:
    """Keep the time of a moment the operator's grace of a quick master reads: he typed to it, it worked, its turn
    ended. A sub agent's end is no end of the master's answer."""
    from scripts.quick import grace as kept
    from scripts.quick import member

    if moment == kept.TYPED:
        folder = _typed_to(payload)
    else:
        folder = "" if moment == kept.ANSWERED and payload.get("agent_id") else member.master_folder(os.environ)
    if folder:
        kept.keep(Path(folder), moment, str(payload.get("prompt") or ""))


def life(moment: str, payload: Mapping[str, Any]) -> None:
    """Keep a sign of life of the quick swarm member whose session ran this hook event, and whether a tool call of it
    began or returned: the silent hour of a crew member is measured from these. The end of a sub agent is a sign of
    life and closes no tool call of its parent."""
    from scripts.quick import member, silence

    found = member.find(os.environ)
    if found is None:
        return
    ended = payload.get("agent_id") and moment in silence.CLOSES
    call = str(payload.get("tool_use_id") or "")
    silence.keep(found.folder, found.seat.seat, "seen" if ended else moment, time.time(), call)


def _typed_to(payload: Mapping[str, Any]) -> str:
    """The folder of the quick swarm whose master the operator typed this prompt to; empty for any other prompt."""
    from hooks.context import master_checkpoints, scheduled_prompts
    from hooks.context.swarm_heartbeat import is_operator_prompt

    words = str(payload.get("prompt") or "")
    if scheduled_prompts.fired(str(payload.get("session_id") or ""), words):
        return ""
    if not is_operator_prompt(words, os.environ.get("AGENTIHOOKS_SWARM", "")):
        return ""
    return master_checkpoints.quick_folder(words)
