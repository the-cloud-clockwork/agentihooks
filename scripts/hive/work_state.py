import os
from pathlib import Path
from typing import Any

from hooks.lifecycle import gitstate, worktrees
from scripts.swarm import naming
from scripts.swarm.store import AgentRecord


def read(agent: AgentRecord, now_ms: int) -> dict[str, Any]:
    root = Path(os.environ.get("WORKTREE_ROOT") or Path.home() / "dev" / "worktrees")
    paths = [path for path in worktrees.nested_worktrees(root) if path.name == naming.plain(agent.name)]
    states = [gitstate.inspect(path, now_ms / 1_000) for path in paths]
    known = bool(states) and all(state is not None and not state.busy and not state.locked for state in states)
    return {
        "execution_id": agent.execution_id,
        "generation": agent.generation,
        "observed_at": now_ms,
        "known": known,
        "dirty": any(state.dirty for state in states if state is not None),
        "unpushed": any(state.unpushed for state in states if state is not None),
    }
