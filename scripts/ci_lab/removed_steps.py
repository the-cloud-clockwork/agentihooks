"""The steps of a gate's base that the graded commit removed together with their scripts, which the lab leaves out.

GitHub grades a gate run with the steps of the graded commit, the lab with those of its base. A step the commit removed
with its script would fail in the lab on the missing file. Every other step of the base is graded, so a commit that
loses a script and keeps its step stays red.
"""

import json
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from typing import Any

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.static_gates import WORD, StaticGate

__all__ = ["line", "names"]


def _slug(title: str) -> str:
    return "-".join(WORD.findall(title.lower()))


def _labels(workflows: Mapping[str, Any]) -> frozenset[str]:
    """Return the id and the title, as a gate name writes it, of every step of every job, a gate or not."""
    found: set[str] = set()
    for workflow in workflows.values():
        jobs: Mapping[str, Any] = workflow.get("jobs") or {}
        for job in jobs.values():
            steps: Sequence[Mapping[str, Any]] = job.get("steps") or ()
            for step in steps:
                title = str(step.get("name") or str(step.get("run") or "").strip().partition("\n")[0])
                found |= {str(step.get("id") or ""), _slug(title)}
    return frozenset(found)


def names(
    request: GradeRequest,
    gates: Sequence[StaticGate],
    base: Container[str],
    head: Container[str],
    workflows: Callable[[], Mapping[str, Any]],
) -> tuple[str, ...]:
    """Return the base's gates the graded commit of a gate run or of the promotion pull request removed: those no step
    of its workflow files shares an id or a title with, that run a script of the base's tree and whose every such script
    is gone from the commit's tree and named by none of those files, neither as a path nor as a module. Every other
    request leaves none out and reads no workflow; workflow files of another shape are a ValueError."""
    if not (request.gate or request.promotion):
        return ()
    own = workflows()
    try:
        labels, text = _labels(own), json.dumps(own, default=str)
    except (AttributeError, TypeError) as error:
        raise ValueError(f"cannot read the workflows of the graded commit: {error}") from error
    found: list[str] = []
    for gate in gates:
        scripts = {module: path for module in gate.modules if (path := f"{module.replace('.', '/')}.py") in base}
        held = any(path in head or path in text or module in text for module, path in scripts.items())
        if scripts and not held and labels.isdisjoint((gate.name.rpartition("/")[2], _slug(gate.step))):
            found.append(gate.name)
    return tuple(found)


def line(left_out: Iterable[str], job: str = "") -> str:
    """Return the line a check's summary adds for the steps left out of its job, or of every job when none is given,
    empty when there are none."""
    listed = [name for name in left_out if not job or name.partition("/")[0] == job]
    if not listed:
        return ""
    return (
        "\nThe graded commit removed these steps of its base with their scripts, so the lab left them out: "
        f"{', '.join(listed)}."
    )
