"""Enforcement MCP tools — operator-curated reminders.

Mirrors the channel_* tool surface but for the enforcement system:
- enforcement_set: register a message told once at session start and once after each compaction
- enforcement_list: list active enforcements
- enforcement_clear: clear by id, by tag, or all
- enforcement_ttl: set one enforcement's time to live, at most 90 days, or never to expire
"""

import json
from pathlib import Path
from typing import Any

import anyio.to_thread

from hooks.common import log
from hooks.mcp._confirm import asking
from hooks.mcp._session import caller_folder, caller_path
from hooks.mcp._tags import OPERATOR


def _scope_cwd(cwd: str) -> str:
    return caller_path(cwd) if cwd else caller_folder()


def _held_section(doc_id: str) -> str:
    """The doctrine id when the calling session's home holds its digest; ValueError when it does not."""
    from hooks.context.doctrine_triggers import section_message
    from hooks.mcp import _library

    home = _library.caller_root()
    if home is None:
        raise ValueError("a section needs a caller whose profile home keeps doctrine")
    section_message(doc_id, home)
    return doc_id


def _named(kind: str, path: str, message: str) -> str | Path | None:
    """What the enforcement points at, None for a message; ValueError when its type and arguments do not fit."""
    from hooks.context.enforcement import resolve_rule_path

    if kind == "section":
        return _held_section(path)
    if kind == "rule":
        if not path:
            raise ValueError("path is required for type=rule")
        if not Path(path).expanduser().is_absolute():
            raise ValueError("MCP rule path must be absolute")
        return resolve_rule_path(path)
    if kind != "message":
        raise ValueError("type must be message, rule or section")
    if not message.strip():
        raise ValueError("message is required for type=message")
    return None


def _clearing_all(enforcement_id: str = "", tag: str = "", local: bool = False, cwd: str = "") -> str:
    """What to ask before a clear that names neither an id nor a tag, "" for any other."""
    if enforcement_id or tag:
        return ""
    return f"Clear all enforcements of {f'the repository of {_scope_cwd(cwd)}' if local else 'this machine'}?"


async def enforcement_list(local: bool = False, cwd: str = "") -> str:
    """List active enforcements with their tag and their ignored compatibility cadence.

    Args:
        local: List only the current repository's entries.
        cwd: Directory inside the target repository; defaults to the session's project directory.

    Returns:
        JSON with the enforcement entries and total count.
    """

    def action() -> str:
        try:
            from hooks.context.enforcement import list_enforcements

            entries = list_enforcements(local=local, cwd=_scope_cwd(cwd) if local else None)
            return json.dumps({"success": True, "enforcements": entries, "count": len(entries)})
        except Exception as e:
            log("MCP enforcement_list failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


async def enforcement_clear(enforcement_id: str = "", tag: str = "", local: bool = False, cwd: str = "") -> str:
    """Clear enforcement messages.

    If enforcement_id is provided: clear that specific enforcement.
    If tag is provided: clear all enforcements with that tag.
    If neither: clear ALL enforcements, once the user agrees; refused where nobody can be asked.

    Args:
        enforcement_id: Specific enforcement ID to clear (optional)
        tag: Tag to clear all matching enforcements (optional)
        local: Clear from the current repository's store instead of the global one.
        cwd: Directory inside the target repository; defaults to the session's project directory.

    Returns:
        JSON with success status and count of enforcements removed.
    """

    def action() -> str:
        try:
            from hooks.context.enforcement import clear_enforcement

            count = clear_enforcement(
                enforcement_id=enforcement_id or None,
                tag=tag or None,
                local=local,
                cwd=_scope_cwd(cwd) if local else None,
            )
            return json.dumps({"success": True, "cleared": count})
        except Exception as e:
            log("MCP enforcement_clear failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


def _lifetime(enforcement_id: str, length: str, never: bool, cwd: str | None) -> dict[str, Any]:
    """Set one enforcement's time to live or never to expire and answer its new end; ValueError for a refusal."""
    from hooks.context import enforcement
    from scripts import ttl as lifetimes

    local = cwd is not None
    if bool(length) == never:
        raise ValueError(lifetimes.ONE_SETTING)
    if never:
        found = enforcement.set_never(enforcement_id, operator=lifetimes.is_operator(), local=local, cwd=cwd)
    else:
        ttl_ms = lifetimes.within_max(lifetimes.parse_ttl(length))
        operator = ttl_ms <= lifetimes.DEFAULT_TTL_MS or lifetimes.is_operator()
        found = enforcement.set_ttl(enforcement_id, ttl_ms, operator=operator, local=local, cwd=cwd)
    if not found:
        raise ValueError(f"no enforcement {enforcement_id!r} in that store")
    ends = {entry.get("id"): entry.get("ends_at") for entry in enforcement.list_enforcements(local=local, cwd=cwd)}
    return {"success": True, "enforcement_id": enforcement_id, "ends": "never" if never else ends.get(enforcement_id)}


async def enforcement_ttl(
    enforcement_id: str = "", ttl: str = "", never: bool = False, local: bool = False, cwd: str = ""
) -> str:
    """Set how long one enforcement lasts: a time to live, or never to expire.

    Without this an enforcement ends seven days after it is set. More than seven days and never
    are the operator's to set, and a time to live is at most 90 days.

    Args:
        enforcement_id: The enforcement to change.
        ttl: Time to live counted from its creation, a count and a unit such as 12h or 90d.
        never: The enforcement never expires; give it instead of ttl.
        local: Change the current repository's store instead of the global one.
        cwd: Directory inside the target repository; defaults to the session's project directory.

    Returns:
        JSON with success status and the new end, "never" for one that never expires.
    """

    def action() -> str:
        try:
            return json.dumps(_lifetime(enforcement_id, ttl, never, _scope_cwd(cwd) if local else None))
        except (ValueError, OSError) as e:
            log("MCP enforcement_ttl failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


TOOLS = (
    enforcement_list,
    enforcement_clear,
    enforcement_ttl,
)
READERS = (enforcement_list,)


def register(mcp: Any) -> None:
    from mcp.types import ToolAnnotations

    async def enforcement_set(
        message: str = "",
        cadence: int = 5,
        tag: str = "",
        matcher: str = "",
        local: bool = False,
        cwd: str = "",
        type: str = "message",
        path: str = "",
    ) -> str:
        """Register an enforcement told once at session start and once after each compaction.

        Global by default: every session on the machine sees it. A rule that
        belongs to one repository must use local=True, which writes
        <git-root>/.agentihooks/enforcements.json and reaches only sessions
        inside that repository. Ends seven days after it is set (enforcement_ttl sets another time
        or never); with a hive configured a global entry goes to the root bundle.

        Args:
            message: Reminder text to inject for type=message.
            cadence: Kept for compatibility and ignored; must be >= 1.
            tag: Optional tag for grouping (lets you clear-by-tag later).
            matcher: Optional tool matcher; the enforcement is then told on its first
                matching tool call and once more on its first match after each compaction.
                Grammar: any, bash, edit, mcp, mcp__<server>, mcp__<server>__<tool>,
                bash.<cli> (e.g. bash.kubectl); join alternatives with "+".
            local: Store it in the current repository only (see above).
            cwd: Directory inside the target repository; defaults to the session's project directory.
            type: Enforcement type: message (default), rule or section.
            path: Absolute UTF-8 rule file path required for type=rule. Its complete
                current contents are read on every injection. For type=section, the
                doctrine id from doctrine://index, told as its digest and read command.

        Returns:
            JSON with success status and enforcement_id.
        """

        def action() -> str:
            try:
                from hooks.context.enforcement import add_enforcement

                if not isinstance(cadence, int) or cadence < 1:
                    return json.dumps({"success": False, "error": "cadence must be int >= 1"})
                named = _named(type, path, message)
                if matcher:
                    from hooks.context.tool_matcher import parse

                    try:
                        parse(matcher)
                    except ValueError as e:
                        return json.dumps({"success": False, "error": f"invalid matcher: {e}"})
                enforcement_id = add_enforcement(
                    message=message,
                    cadence=cadence,
                    tag=tag or None,
                    matcher=matcher or None,
                    local=local,
                    cwd=_scope_cwd(cwd) if local else None,
                    enforcement_type=type,
                    path=named,
                )
                if enforcement_id:
                    return json.dumps(
                        {
                            "success": True,
                            "enforcement_id": enforcement_id,
                            "cadence": cadence,
                            "tag": tag or None,
                            "matcher": matcher or None,
                            "type": type,
                            "path": str(named) if named else None,
                            "scope": "local" if local else "global",
                        }
                    )
                return json.dumps({"success": False, "error": "Invalid enforcement"})
            except Exception as e:
                log("MCP enforcement_set failed", {"error": str(e)})
                return json.dumps({"success": False, "error": str(e)})

        return await anyio.to_thread.run_sync(action)

    mcp.tool(
        enforcement_set,
        output_schema=None,
        tags={OPERATOR},
        annotations=ToolAnnotations(read_only_hint=False),
        meta=None,
    )
    for function in TOOLS:
        registered = asking(function, _clearing_all) if function is enforcement_clear else function
        mcp.tool(
            registered,
            output_schema=None,
            tags={OPERATOR},
            annotations=ToolAnnotations(read_only_hint=function in READERS),
            meta=None,
        )
