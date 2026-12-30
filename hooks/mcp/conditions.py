"""Condition MCP tools — create, inspect and remove condition scripts from a session."""

import json
from pathlib import Path
from typing import Any

import anyio.to_thread

from hooks.common import log
from hooks.mcp._session import caller_folder, caller_path
from hooks.mcp._tags import OPERATOR


def _folder(cwd: str) -> str:
    return caller_path(cwd) if cwd else caller_folder()


async def condition_list(cwd: str = "") -> str:
    """List condition layers (bundle, profiles, runtime, directory), the active
    conditions in execution order, and files whose names do not parse.

    Args:
        cwd: directory whose repository's directory layer to include; defaults
            to the session's project directory.
    """

    def action() -> str:
        try:
            from hooks.context.conditions import inventory

            result = inventory(_folder(cwd))
            conditions = [
                {
                    k: e[k]
                    for k in ("file", "step", "matcher", "name", "async", "source", "path", "order", "filter")
                    if k in e
                }
                for e in result["conditions"]
            ]
            return json.dumps({"success": True, **result, "conditions": conditions})
        except Exception as e:
            log("MCP condition_list failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


async def condition_show(file: str, cwd: str = "") -> str:
    """Return the script of an active condition by file name (see condition_list).

    Args:
        file: the condition's file name, e.g. "pre-bash.kubectl-readonly.sh".
        cwd: as in condition_list.
    """

    def action() -> str:
        try:
            from hooks.context.conditions import inventory

            match = next((e for e in inventory(_folder(cwd))["conditions"] if e["file"] == file), None)
            if match is None:
                return json.dumps({"success": False, "error": f"no active condition named {file!r}"})
            return json.dumps(
                {
                    "success": True,
                    "path": match["path"],
                    "source": match["source"],
                    "script": Path(match["path"]).read_text(),
                }
            )
        except Exception as e:
            log("MCP condition_show failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


async def condition_clear(file: str, scope: str = "", cwd: str = "") -> str:
    """Delete a condition file. A swarm engineer, ci, planner, dispatcher or reviewer does not change conditions
    (condition_set, condition_clear); every other session, master, slave, expert, quick swarm master or unbound, does.

    Args:
        file: the condition's file name.
        scope: "global", "shared", "user", "profile" or "directory" when the name exists in several layers.
        cwd: as in condition_list.
    """

    def action() -> str:
        try:
            from hooks.context.conditions import ConditionError, remove_condition, require_master

            try:
                require_master()
                result = remove_condition(file=file, scope=scope, cwd=_folder(cwd))
            except ConditionError as e:
                return json.dumps({"success": False, "error": str(e)})
            return json.dumps({"success": True, **result})
        except Exception as e:
            log("MCP condition_clear failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


TOOLS = (
    condition_list,
    condition_show,
    condition_clear,
)
READERS = (
    condition_list,
    condition_show,
)


def register(mcp: Any) -> None:
    from mcp.types import ToolAnnotations

    async def condition_set(
        step: str,
        matcher: str,
        name: str,
        script: str,
        language: str = "bash",
        scope: str = "global",
        profile: str = "",
        cwd: str = "",
        run_async: bool = False,
        replace: bool = False,
    ) -> str:
        """Create a condition: a script agentihooks runs on every matching tool call.

        A swarm engineer, ci, planner, dispatcher or reviewer does not change conditions (condition_set,
        condition_clear); every other session, master, slave, expert, quick swarm master or unbound, does.
        The condition is live from the next matching tool call.

        The script receives the hook payload as JSON on stdin (tool_name, tool_input,
        tool_response on post, session_id, cwd, transcript_path) plus AH_* env vars.
        stdout: nothing, plain text (context for the agent), or JSON with context,
        tool_input (pre: rewrite), tool_output (post: replace), decision allow|ask|deny,
        reason. Exit 2 denies the call (pre) with stderr as the reason.

        Args:
            step: "pre" (before the tool runs), "post" (after it succeeds),
                "stop" (when the agent stops; exit 2 or decision deny keeps it working) or
                "start" (at SessionStart; context only, it can never deny or rewrite).
            matcher: "" or any for stop and start; otherwise any, a tool name (bash, edit, write, read, webfetch), mcp,
                mcp__<server>, mcp__<server>__<tool>, bash.<cli> (e.g. bash.kubectl);
                join alternatives with "+".
            name: letters, digits and "_" only.
            script: the script body.
            language: "bash", "python" or "filter" (script is the filter YAML, checked against the
                filter schema; written as <step>-<matcher>-<name>.filter.yaml).
            scope: "global" (bundle-wide; ~/.agentihooks when no bundle is linked, refused while a hive is configured),
                "shared" (the shared bundle), "user" (the personal user bundle), "profile" (one profile of
                the chain), or "directory"
                (<git-root>/.agentihooks/conditions of the current repository).
            profile: profile name for scope="profile"; defaults to the chain's first.
            cwd: directory inside the target repository for scope="directory".
            run_async: run detached; its output is ignored.
            replace: overwrite an existing condition with the same file name.
        """

        def action() -> str:
            try:
                from hooks.context.conditions import ConditionError, create_condition, require_master

                try:
                    require_master()
                    result = create_condition(
                        step=step,
                        matcher=matcher,
                        name=name,
                        script=script,
                        language=language,
                        scope=scope,
                        profile=profile,
                        cwd=_folder(cwd) if cwd or scope == "directory" else None,
                        run_async=run_async,
                        replace=replace,
                    )
                except ConditionError as e:
                    return json.dumps({"success": False, "error": str(e)})
                return json.dumps({"success": True, **result})
            except Exception as e:
                log("MCP condition_set failed", {"error": str(e)})
                return json.dumps({"success": False, "error": str(e)})

        return await anyio.to_thread.run_sync(action)

    mcp.tool(
        condition_set,
        output_schema=None,
        tags={OPERATOR},
        annotations=ToolAnnotations(read_only_hint=False),
        meta=None,
    )
    for function in TOOLS:
        mcp.tool(
            function,
            output_schema=None,
            tags={OPERATOR},
            annotations=ToolAnnotations(read_only_hint=function in READERS),
            meta=None,
        )
