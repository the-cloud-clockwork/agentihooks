"""Per agent Serena roots for one Claude session.

The parent and every sub agent of a Claude session share one MCP session on the Serena router, so the router alone
cannot tell them apart. PreToolUse records the worktree root each agent activates, keyed by session id and agent id
(empty for the parent), and puts that root on the agent's later Serena calls, which the router routes by.
"""

from __future__ import annotations

import contextlib
import hashlib
import subprocess
import time
from pathlib import Path
from typing import Any

from hooks import _redis, config
from hooks.serena_router.binding import ROOT_ARG, BindingError, resolve

PREFIX = "mcp__serena__"
ACTIVATE = f"{PREFIX}activate_project"
TTL_SECONDS = 7 * 24 * 3600
ROOT_FOLDER = "serena_root"


def _key(session_id: str) -> str:
    return _redis.redis_key("serena_root", session_id)


def _root_file(session_id: str, agent_id: str) -> Path:
    key = f"{session_id}\n{agent_id}".encode()
    return config.AGENTIHOOKS_HOME / ROOT_FOLDER / f"{hashlib.sha256(key).hexdigest()}.root"


def _prune(folder: Path) -> None:
    cutoff = time.time() - TTL_SECONDS
    for kept in folder.glob("*.root*"):
        with contextlib.suppress(OSError):
            if kept.stat().st_mtime < cutoff:
                kept.unlink()


def remember(session_id: str, agent_id: str, root: str) -> None:
    """Keep the root an agent activated on disk, so a host without Redis still knows where its edits land."""
    path = _root_file(session_id, agent_id)
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _prune(path.parent)
        temporary.write_text(root, encoding="utf-8")
        temporary.replace(path)
    except OSError:
        return


def _kept_root(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def activated_root(session_id: str, agent_id: str) -> str:
    """The root an agent activated, else its parent's, read from disk, or an empty string when neither activated one."""
    return _kept_root(_root_file(session_id, agent_id)) or _kept_root(_root_file(session_id, ""))


def record(session_id: str, agent_id: str, project: str) -> None:
    """Store the checkout root an agent activated under its own agent id, on disk and in Redis when it is reachable.

    A path outside a checkout is not stored. The disk copy keeps the binding readable when Redis is missing.
    """
    try:
        root, _kind = resolve(project)
    except (BindingError, OSError, subprocess.SubprocessError):
        return
    remember(session_id, agent_id, str(root))
    client = _redis.get_redis()
    if client is None:
        return
    from scripts.swarm.store_faults import StoreError

    try:
        client.hset(_key(session_id), agent_id, str(root))
        client.expire(_key(session_id), TTL_SECONDS)
    except StoreError:
        return


def root_for(session_id: str, agent_id: str) -> str:
    """The root an agent activated, else its parent's, because a sub agent works in its parent's worktree. The copy on
    disk answers on a host without Redis."""
    client = _redis.get_redis()
    if client is None:
        return activated_root(session_id, agent_id)
    from scripts.swarm.store_faults import StoreError

    try:
        roots = client.hgetall(_key(session_id))
    except StoreError:
        return activated_root(session_id, agent_id)
    root = roots.get(agent_id) or roots.get("")
    return root if isinstance(root, str) else ""


def rewrite(payload: dict[str, Any]) -> dict[str, str] | None:
    """Record an activation, or return the input patch that carries the calling agent's root on a Serena call."""
    tool_name = str(payload.get("tool_name"))
    session_id = payload.get("session_id")
    if not session_id or not tool_name.startswith(PREFIX):
        return None
    agent_id = payload.get("agent_id") or ""
    if tool_name == ACTIVATE:
        tool_input: dict[str, Any] = payload.get("tool_input") or {}
        record(session_id, agent_id, str(tool_input.get("project")))
        return None
    root = root_for(session_id, agent_id)
    return {ROOT_ARG: root} if root else None
