import json
import os
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from hooks.common import log
from hooks.compat import fcntl
from hooks.config import AGENTIHOOKS_HOME
from hooks.connectors.attempt import attempt
from hooks.context import master_coding, worker_mode
from scripts.aicode_tokens import atomic_write
from scripts.swarm_ledger import plan_read

STATE_DIR = AGENTIHOOKS_HOME / "swarm-refocus"
DEFAULT_MAX_CHARS = 1500
PROMPT_WAIT_S = 0.9
FOCUS_READ = "Every loop run agentihooks api --slug <slug> get focus; fix idle ones; only his words clear his orders."


def build_block(ledger, task_id, cap):
    if master_coding.MASTER_TASK.fullmatch(task_id):
        return _master_block(ledger, cap)
    task = next((t for t in ledger.get("tasks", []) if t.get("id") == task_id), None)
    if not task:
        return ""
    phase = next((p for p in ledger.get("phases", []) if p.get("id") == task.get("phase")), {})
    share = cap // 5
    head = (
        f"=== SWARM REFOCUS: {ledger.get('title', '')} ===\n"
        f"Plan: {_clip(ledger.get('overview', ''), share)}\n"
        f"Phase: {phase.get('title', '')}: {_clip(phase.get('description', ''), share)}\n"
        f"Your task {task_id}: {task.get('title', '')}\n"
        + (f"{plan_read.pointer(task)}\n" if task.get("plan_lines") else "")
    )
    return _clip(head + task.get("description", ""), cap)


def _master_block(ledger: dict, cap: int) -> str:
    share = cap // 5
    priorities = "; ".join(item.get("text", "") for item in ledger.get("priorities", []))
    return _clip(
        f"=== SWARM REFOCUS: {_clip(ledger.get('title', ''), share)} ===\n"
        "Master obligations: Troubleshoot with read only diagnostics, plan with the operator, "
        "configure the swarm, the ledger and the operator's environment with him through the agentihooks commands "
        "and tools, handle operator inbox items, keep progress current through agentihooks api and judge it; "
        "never edit code or config files in a repository, commit, merge or claim a task.\n"
        f"{FOCUS_READ}\n"
        + (f"Open swarm lanes: {_clip('; '.join(ledger['swarm_lanes']), share)}\n" if ledger.get("swarm_lanes") else "")
        + f"Plan: {_clip(ledger.get('overview', ''), share)}\n"
        f"Priorities: {_clip(priorities, share)}\n"
        f"Active phases: {_clip(_phases(ledger), share * 2)}",
        cap,
    )


def _phases(ledger: dict[str, Any]) -> str:
    """The open phases: those an operator order stands on first, oldest order first, by id and title, then the
    rest."""
    from scripts.swarm import orders

    ordered: list[tuple[int, str]] = []
    rest: list[str] = []
    for phase in ledger.get("phases", []):
        if phase.get("done"):
            continue
        at = None if orders.closed(phase) else orders.marked(phase)
        if at is None:
            rest.append(f"{phase.get('title', '')}: {phase.get('description', '')}")
        else:
            ordered.append((at, f"operator order {phase.get('id', '')} {phase.get('title', '')}"))
    return "; ".join([text for _, text in sorted(ordered)] + rest)


def refocus_context(session_id: str, event: str, environ: Mapping[str, str] | None = None) -> str:
    """The swarm intent block on the session's first prompt or tool call and once after each compaction; the ledger is
    read only when the block is due. A prompt waits PROMPT_WAIT_S for it, and a slower read leaves it due."""
    env = os.environ if environ is None else environ
    binding = _binding(env)
    if not (binding and session_id) or worker_mode.active(env):
        return ""
    with _session_state(session_id) as state:
        if not _due(state, event):
            state["last"] = event
            return ""
    block = _in_time(partial(_read_block, env, *binding)) if event == "prompt" else _read_block(env, *binding)
    if not block:
        return ""
    with _session_state(session_id) as state:
        due = _due(state, event)
        state.update(delivered=True, compacted=False, last=event)
    return block if due else ""


def _read_block(env: Mapping[str, str], slug: str, task_id: str) -> str:
    ledger = _read_ledger(_ledger_dir(env), slug, task_id)
    if not ledger:
        return ""
    if master_coding.MASTER_TASK.fullmatch(task_id) and (lanes := _open_lanes(slug, env)):
        ledger = {**ledger, "swarm_lanes": lanes}
    return build_block(ledger, task_id, _int(env, "AGENTIHOOKS_REFOCUS_MAX_CHARS", DEFAULT_MAX_CHARS))


def _in_time(read: Callable[[], str]) -> str:
    found = attempt(read, PROMPT_WAIT_S)
    if found.fault:
        log("swarm refocus left to the next tool call", {"fault": found.fault, "error": found.detail})
    return found.answer or ""


def _due(state: Mapping[str, Any], event: str) -> bool:
    fresh_compaction = event == "compact" and state.get("last") != "compact"
    return fresh_compaction or bool(state.get("compacted")) or not state.get("delivered")


def _open_lanes(slug: str, env: Mapping[str, str]) -> list[str]:
    """The lines of the swarm's open lanes, the store asked for their settings only when one beyond the first is open."""
    from scripts.swarm import hook_redis, lane_lines
    from scripts.swarm.store import RedisStore

    return lane_lines.read(slug, lambda: RedisStore(hook_redis.client(dict(env))).config(slug))


def mark_compacted(session_id: str, environ: Mapping[str, str] | None = None) -> None:
    """Record a PreCompact, so the next prompt, tool call or start re-delivers the block once."""
    if not (_binding(os.environ if environ is None else environ) and session_id):
        return
    with _session_state(session_id) as state:
        state.update(compacted=True, last="pre_compact")


def _binding(env):
    slug, task_id = env.get("AGENTIHOOKS_SWARM", ""), env.get("AGENTIHOOKS_SWARM_TASK", "")
    return (slug, task_id) if slug and task_id else None


def _ledger_dir(env):
    return Path(env.get("LEDGER_DIR") or Path.home() / "development-ledger").expanduser()


def _int(env, name, default):
    try:
        return max(1, int(env.get(name) or default))
    except ValueError:
        return default


def _clip(text, limit):
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _focus_keys(task_id: str) -> tuple[str, ...]:
    focus = ("priorities",) if master_coding.MASTER_TASK.fullmatch(task_id) else (f"tasks/{task_id}",)
    return "title", "overview", "phases", *focus


def pending_read(session_id: str, event: str) -> tuple[Path, str, tuple[str, ...]] | None:
    binding = _binding(os.environ)
    if not (binding and session_id) or worker_mode.active():
        return None
    state = _read_json(STATE_DIR / f"{session_id}.json")
    if not _due(state if isinstance(state, dict) else {}, event):
        return None
    return _ledger_dir(os.environ), binding[0], _focus_keys(binding[1])


def _read_ledger(folder: Path, slug: str, task_id: str) -> dict[str, Any] | None:
    from scripts.swarm_ledger.prompt_read import CURRENT
    from scripts.swarm_ledger.storage import read_ledger

    keys = _focus_keys(task_id)
    if reader := CURRENT.get():
        shared, state = reader.refocus(folder, slug, keys)
        if shared:
            return state
    return read_ledger(folder, slug, *keys)


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@contextmanager
def _session_state(session_id: str) -> Generator[dict[str, Any]]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{session_id}.json"
    with path.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        state = _read_json(path) or {}
        yield state
        atomic_write(path, json.dumps(state).encode(), 0o600)
