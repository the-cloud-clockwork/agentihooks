"""Live check that the operator's plain profile starts with its hard floors and keeps every rule it moved off the start
readable by its id, compiled from the loaded bundle the way an install compiles it."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

PROFILE = "anton"
FLOORS = (
    "shared/precedence",
    "shared/code-is-the-source-of-truth-hard-floor",
    "shared/security",
    "CI-MANIFESTO#2",
    "CI-MANIFESTO#5",
    "rule/credential-files",
    "rule/git-workflow",
    "rule/operator-protections",
    "rule/wsl-restart",
)
WHOLE = (
    "shared/precedence",
    "shared/code-is-the-source-of-truth-hard-floor",
    "shared/security",
    "rule/operator-protections",
    "rule/wsl-restart",
)


def _switched(chain: list[tuple[str, Path]]) -> bool:
    """Whether a start compiled by the switch fits its limit and holds the whole floors, and each other floor and rule
    is read back whole."""
    from hooks.context import quarantine
    from scripts.profiles import compiled, doctrine, render

    start = render.native_start(chain)
    with TemporaryDirectory() as folder:
        home = Path(folder)
        plan = render.native_plan(chain, home, on=True)
        if start is None or plan is None:
            return False
        doctrine.write(home, compiled.record(plan, start))
        told = quarantine.passages(compiled.start_text(start, ("", "")))
        texts = {doc.id: doc.text for doc in plan.docs}
        bodies = [quarantine.passages(doctrine.front(texts.get(name, ""))[1]).strip() for name in WHOLE]
        read = [name for name in texts if name.startswith("rule/") or name in FLOORS]
        return (
            len(told) <= render.START_CEILING
            and all(body and body in told for body in bodies)
            and set(FLOORS) <= set(read)
            and all(doctrine.read(home, name) == texts[name] for name in read)
        )


def on_demand() -> bool:
    """Whether each floor is whole in the start text, and each moved rule is absent there and read back whole; a
    profile that says disclosure on answers by its compiled start."""
    from hooks.context import quarantine
    from scripts.profiles import doctrine, render

    chain = cast(Any, render)._chain(PROFILE)
    if render.native.switched(chain):
        return _switched(chain)
    with TemporaryDirectory() as folder:
        home = Path(folder)
        compiled = render.native_plan(chain, home)
        if compiled is None:
            return False
        doctrine.write(home, compiled)
        start = render.native_persona(compiled, chain, ("", ""))
        texts = {doc.id: doc.text for doc in compiled.docs}
        moved = [name for name in texts if name.startswith("rule/") and compiled.placed[name] == "demand"]

        def starts(name: str) -> bool:
            body = quarantine.passages(texts.get(name, "")).strip()
            return bool(body) and body in start

        kept = all(doctrine.read(home, name) == texts[name] and not starts(name) for name in moved)
        return bool(moved) and kept and all(map(starts, FLOORS))
