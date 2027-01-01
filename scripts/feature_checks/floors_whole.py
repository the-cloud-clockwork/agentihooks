"""Live check that the common start text of a role holds each floor of the linked bundle word for word and once, inside
its limits, compiled the way a home with the compiled layout is. The role's own text has its own limit and is left
out."""

import os
import re
from pathlib import Path
from typing import Any, cast

ROLE = "engineer"
FLOORS = {
    ".claude/CLAUDE.md": (
        "## Response Persona Baseline communication style (CRITICAL)",
        "## Precedence",
        "## Code Is the Source of Truth (HARD FLOOR)",
        "## Security",
    ),
    ".claude/rules/operator-protections.md": ("# Operator Protections (HARD RULE)",),
}


def _section(text: str, heading: str) -> str:
    """The lines from a heading to the next one of its level or above, cut apart from the compiler's own slicer."""
    _, found, rest = f"\n{text}".partition(f"\n{heading}\n")
    level = len(heading.partition(" ")[0])
    return f"{heading}\n{re.split(rf'(?m)^#{{1,{level}}} ', rest)[0]}".strip() if found else ""


def _start(bundle: Path) -> str:
    """The start text the role compiles to without its own text, or nothing when the compiler refuses."""
    from hooks.doctrine.schema import DoctrineError
    from scripts.doctrine.compile import compile
    from scripts.profiles import compiled, render

    private = cast(Any, render)
    chain = cast(list[tuple[str, Path]], private._chain(ROLE))
    try:
        layers = [origin.doctrine for origin in cast(list[compiled.Origin], private._origins(bundle, chain))]
        names = [(name, "") for name, _ in cast(list[tuple[str, str]], cast(Any, compiled)._roles(chain))]
        return render.native_persona(compile(layers, names, "claude"), chain, ("", ""))
    except DoctrineError:
        return ""


def whole() -> bool:
    """Whether each floor of the linked bundle stands whole and once in the common start text, and that text and its
    index fit their limits."""
    from hooks.context import profile_chain
    from hooks.context.injection_budget import units
    from hooks.doctrine import budget, index
    from scripts.doctrine.compile import MCP_POINTER
    from scripts.instruction_register import operator_rules
    from scripts.profiles.compiled import JOINER

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    if bundle is None:
        return False
    head, pointer, _ = _start(bundle).partition(MCP_POINTER)
    common = head.partition(JOINER)[2]
    named = common.strip().rpartition("\n\n")[2]
    ended = operator_rules.lapsed(bundle)
    texts = {name: (bundle / name).read_text() for name in FLOORS}
    floors = [ended.drop(_section(texts[name], heading)) for name, headings in FLOORS.items() for heading in headings]
    return (
        bool(pointer)
        and budget.measure("kernel", common + pointer) is None
        and "doctrine://" in named
        and units(named) <= index.LIMIT
        and all(floor and common.count(floor) == 1 for floor in floors)
    )
