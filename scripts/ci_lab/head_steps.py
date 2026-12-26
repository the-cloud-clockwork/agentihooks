"""The static steps a gate's graded commit adds or writes differently, which the lab runs beside those of its base.

GitHub grades a gate run with the steps of the graded commit. The lab keeps every step of the base, so a commit cannot
loosen its own grading, and plans each step only the commit writes under a marked name. A worker that does not know the
mark finds no such step and ends the unit without a verdict, never green. Such a step gets no secret, since the commit
also wrote the code that would read it.
"""

import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from scripts.ci_lab import expressions, static_exclusions
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.static_gates import REGISTRY, SECRETS, WHOLE_TREE, WORKFLOW, StaticGate, discover

__all__ = ["MARK", "Commit", "Steps", "line", "plan", "written"]

MARK = "@head"
DISPATCHED = frozenset({"github.event_name", "github.event.inputs.head"})


@dataclass(frozen=True)
class Commit:
    """The graded commit: its sha, its file paths, git over its mirror and how to read its parsed workflow files."""

    sha: str
    files: Collection[str]
    git: Callable[..., str]
    workflows: Callable[[], Mapping[str, Any]]

    def _text(self, path: str) -> str:
        return self.git("show", f"{self.sha}:{path}") if path in self.files else "{}"

    def gates(self) -> tuple[StaticGate, ...]:
        """Return the static gates the commit's own Tests workflow holds, none when it has no such file."""
        path = WORKFLOW.as_posix()
        if path not in self.files:
            return ()
        try:
            return discover(self._text(path), json.loads(self._text(REGISTRY.as_posix())), self.workflows())
        except (AttributeError, TypeError) as error:
            raise ValueError(f"cannot read the steps of the graded commit: {error}") from error

    def excluded(self) -> dict[str, str]:
        """Return the exclusion catalog of the commit."""
        return static_exclusions.read(self._text(static_exclusions.PATH))


@dataclass(frozen=True)
class Steps:
    """The steps of a grade: those that get a unit, those its check text answers for, the names of those that keep a
    group from being decided by the lab, and the names of those left to GitHub's own run."""

    graded: tuple[StaticGate, ...]
    held: tuple[StaticGate, ...]
    blocked: tuple[str, ...]
    left: frozenset[str]


def _wording(gate: StaticGate) -> tuple[object, ...]:
    return gate.run, gate.env, gate.condition, gate.producers, gate.matrix


def _runs(gate: StaticGate, excluded: Collection[str]) -> bool:
    """Return whether the lab can run a step of the graded commit. The lab reads the event as a pull request with no
    inputs and a gate run is dispatched, so a condition on either could skip here a step GitHub runs."""
    named = gate.name.removesuffix(MARK) in excluded
    conditions = (gate.condition, *(producer.condition for producer in gate.producers))
    dispatched = any(DISPATCHED & expressions.reads(condition, ()) for condition in conditions)
    return not (gate.missing or named or dispatched or any(name.startswith(SECRETS) for name in gate.reads))


def plan(
    request: GradeRequest,
    base: Sequence[StaticGate],
    skipped: tuple[Collection[str], tuple[str, ...]],
    listed: Collection[str],
    commit: Commit,
) -> Steps:
    """Return the steps of a grade from the gates of its base, the names its catalog excludes and those the graded
    commit removed, the groups the lab decides and the graded commit. A gate run and the promotion pull request add
    each step the commit adds or writes differently, keyed on the whole tree. One the lab cannot run is left to
    GitHub's own run; in a group the lab decides GitHub skips that run, so there it keeps its unit, which the worker
    refuses, and the group ends without a verdict."""
    excluded, left_out = skipped
    held = tuple(gate for gate in base if gate.name not in left_out)
    graded = tuple(gate for gate in held if not gate.missing and gate.name not in excluded)
    if not (request.gate or request.promotion):
        return Steps(graded, held, left_out, frozenset(excluded))
    known = {gate.name: _wording(gate) for gate in base}
    own = [
        replace(gate, name=f"{gate.name}{MARK}", paths=WHOLE_TREE, base_paths=WHOLE_TREE)
        for gate in commit.gates()
        if known.get(gate.name) != _wording(gate)
    ]
    unfit = {gate.name for gate in own if not _runs(gate, {*excluded, *commit.excluded()})}
    blocked = {name for name in unfit if name.partition("/")[0] in listed}
    return Steps(
        (*graded, *(gate for gate in own if gate.name not in unfit - blocked)),
        (*held, *(gate for gate in own if gate.name not in blocked)),
        (*left_out, *sorted(blocked)),
        frozenset({*excluded, *(unfit - blocked)}),
    )


def written(name: str, head: Path, grader: Path, found: Callable[[Path, str], StaticGate]) -> StaticGate:
    """Return the step a unit names, a marked one from the graded commit's tree and every other from the grader's. A
    marked step the lab cannot run raises ValueError before anything of it runs."""
    if not name.endswith(MARK):
        return found(grader, name)
    gate = replace(found(head, name.removesuffix(MARK)), name=name)
    catalogs = [tree / static_exclusions.PATH for tree in (head, grader)]
    excluded = {step for path in catalogs if path.is_file() for step in static_exclusions.read(path.read_text())}
    if not _runs(gate, excluded):
        raise ValueError(f"the lab cannot run {name}: it reads a secret, the event or an unknown name, or is excluded")
    return gate


def line(members: Iterable[str]) -> str:
    """Return the line a check's summary adds for the steps among its units that the graded commit adds or changes,
    empty when there are none."""
    named = [name.removesuffix(MARK) for name in members if name.endswith(MARK)]
    if not named:
        return ""
    return (
        "\nThe graded commit adds or changes these steps, so the lab grades each as it writes it or ends it without "
        f"a verdict: {', '.join(named)}."
    )
