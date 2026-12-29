"""Live check that the browser rule is told beside the browser tools, not at the start, and that the loaded bundle's
guard refuses a resize of the window, asked as the hook asks it."""

from tempfile import TemporaryDirectory
from typing import Any, cast

GUARD = "blank_tab_guard.py"
RULE = "rule/playwright"
RETIRED = {"bundle-no-browser-resize", "bundle-playwright-reconnect", "bundle-playwright-blank-tabs"}
LOOK = "mcp__playwright-cmd__browser_snapshot"
RESIZE = "mcp__playwright-cmd__browser_resize"
OTHER = "mcp__window-tools__browser_resize"
SECONDS = 30


def _rule_alone() -> bool:
    """Whether the browser rule is the one entry whose tools name a browser and none of the retired orders is listed."""
    from hooks.context import doctrine_triggers, enforcement, tool_matcher

    entries = [*enforcement.load_all_enforcements(), *doctrine_triggers.entries()]
    bound = {entry["id"]: entry.get("matcher") or "+".join(entry.get("tools", [])) for entry in entries}
    bound = {identifier: matcher for identifier, matcher in bound.items() if "playwright" in matcher}
    told = list(bound) == [RULE] and cast(Any, tool_matcher).parse(bound[RULE]).matches(LOOK)
    return told and RETIRED.isdisjoint(entry.get("id") for entry in entries)


def _resize_refused() -> bool:
    """Whether the one guard the condition index names refuses a resize of a browser and passes the other calls."""
    from hooks.context import conditions

    runner = cast(Any, conditions)

    def codes(tool: str, folder: str) -> list[int | None]:
        call: dict[str, Any] = {"tool_name": tool, "cwd": folder, "tool_input": {}}
        entries = runner.matching("pre", tool, call["tool_input"], cwd=folder)
        guards = [e for e in entries if e["source"] == "bundle" and runner.short_name(e["file"]) == GUARD]
        return [runner.execute(guard, "pre", call, SECONDS).get("returncode") for guard in guards]

    with TemporaryDirectory() as folder:
        return codes(RESIZE, folder) == [2] and all(codes(tool, folder) == [0] for tool in (LOOK, OTHER))


def told_once() -> bool:
    """Whether a browser call is told the browser rule alone and only a resize of the window is refused."""
    return _rule_alone() and _resize_refused()
