"""The quick swarm block a quick swarm member receives, once at its start and once after each compaction."""

import json
import os
from collections.abc import Mapping

STATE_DIR = "quick_refocus"


def refocus(session_id: str, event: str, environ: Mapping[str, str] | None = None) -> str:
    """The quick swarm block on the member's first prompt or tool call and once after each compaction."""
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
    return seeds.block(found) if due else ""
