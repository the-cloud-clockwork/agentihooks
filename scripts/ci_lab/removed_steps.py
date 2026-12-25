"""The steps of a gate's base that the graded commit removed together with their scripts, which the lab leaves out.

GitHub grades a gate run with the steps of the graded commit, the lab with those of its base. A step the commit removed
with its script would fail in the lab on the missing file. Every other step of the base is graded, so a commit that
loses a script and keeps its step stays red.
"""

import json
from collections.abc import Callable, Container, Iterable, Mapping, Sequence

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.static_gates import WORKFLOW, StaticGate, discover

__all__ = ["line", "names"]


def names(
    request: GradeRequest,
    gates: Sequence[StaticGate],
    base: Container[str],
    head: Container[str],
    workflows: Callable[[], Mapping[str, object]],
) -> tuple[str, ...]:
    """Return the base's gates the graded commit of a gate run or of the promotion pull request removed: those its own
    workflow holds no gate of that name for, that run a script of the base's tree and whose every such script is gone
    from the commit's tree and named by none of its parsed workflow files, neither as a path nor as a module. Every
    other request leaves none out and reads no workflow."""
    if not (request.gate or request.promotion):
        return ()
    own = workflows()
    kept = {gate.name for gate in discover(json.dumps(own[WORKFLOW.name], default=str), reusable=own)}
    text = json.dumps(own, default=str)
    found: list[str] = []
    for gate in gates:
        scripts = {module: path for module in gate.modules if (path := f"{module.replace('.', '/')}.py") in base}
        held = any(path in head or path in text or module in text for module, path in scripts.items())
        if gate.name not in kept and scripts and not held:
            found.append(gate.name)
    return tuple(found)


def line(left_out: Iterable[str], job: str = "") -> str:
    """Return the line a check's summary adds for the steps left out of its job, or of every job when none is given,
    empty when there are none."""
    listed = [name for name in left_out if not job or name.partition("/")[0] == job]
    if not listed:
        return ""
    return (
        f"\nThe graded commit removed {len(listed)} steps of its base and their scripts, so the lab left them out: "
        f"{', '.join(listed)}."
    )
