"""Live check that the operator's plain profile lists the skills its overlays ship, compiled from the loaded bundle the
way an install compiles it."""

from pathlib import Path
from typing import Any, cast

from scripts.feature_checks.plain_profile import PROFILE


def listed() -> bool:
    """Whether an overlay of the plain profile ships a skill and each such skill is on the skill line of its start."""
    from scripts.profiles import render

    chain = cast(Any, render)._chain(PROFILE)
    worn = cast(Any, render)._overlays(chain)
    manifests = [found for name, path in chain if name in worn for found in path.glob(".claude/skills/*/SKILL.md")]
    compiled = render.native_plan(chain, Path("home"))
    if compiled is None:
        return False
    lines = render.native_persona(compiled, chain, ("", "")).splitlines()
    named = next((line for line in lines if line.startswith("Available skills: ")), "")
    shown = named.removeprefix("Available skills: ").split(", ")
    return bool(manifests) and all(f"/{found.parent.name}" in shown for found in manifests)
