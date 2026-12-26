"""Refuse a commit that drops, silences or empties a step of a check job with no record of it.

The protected grader compares the jobs of a commit with those of its base, not the steps inside them. This reads the
steps of the static check jobs and of the workflows they call, and names a base step that is gone, that got
continue-on-error, whose changed condition skips it in a gate run, or whose command no longer calls the check it
called. A step moved or renamed keeps its place when it still calls that check. .github/retired-steps.json lets a loss
through with the job, the step, the task and the reason.
"""

import argparse
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from scripts import ci_wiring
from scripts.ci_lab import expressions
from scripts.ci_lab.static_gates import COORDINATOR, STATIC_JOBS, WORD, WORKFLOW, commands

__all__ = ["RECORDS", "Step", "lost", "main", "steps"]

RECORDS = Path(".github/retired-steps.json")
FIELDS = frozenset({"job", "step", "task", "reason"})
CALLED = "./.github/workflows/"
GATE_RUN = {"github.event_name": "workflow_dispatch", "github.ref": "refs/heads/dev"}

Workflows = Mapping[str, Mapping[Any, Any]]
Key = tuple[str, str]


@dataclass(frozen=True)
class Step:
    """A step that runs a command: its job, a called workflow's as caller/job, its id or the words of its title, its
    condition, whether its failure or its job's is ignored, whether a gate run skips its job, and the tools, modules
    and scripts its command calls as a check."""

    job: str
    name: str
    title: str
    condition: str
    ignored: bool
    idle: bool
    calls: frozenset[str]

    @property
    def key(self) -> Key:
        """The job and the name a record gives the step."""
        return self.job, self.name


def _condition(body: Mapping[str, Any]) -> str:
    condition = body.get("if", "")
    return str(condition).lower() if isinstance(condition, bool) else str(condition).strip()


def _ignored(body: Mapping[str, Any]) -> bool:
    return str(body.get("continue-on-error") or False).lower() != "false"


def _calls(run: str) -> frozenset[str]:
    tools, modules = commands(run)
    scripts = (match.group(1) for match in COORDINATOR.finditer(run))
    return frozenset({*(tool for tool in tools if tool != "python"), *modules, *scripts}) or frozenset(tools)


def _jobs(
    workflows: Workflows, jobs: Mapping[str, Any], prefix: str = "", skipped: bool = False
) -> Iterator[tuple[str, Mapping[str, Any], bool]]:
    """Yield each job that has steps with its name and whether a gate run skips it or the job that calls it."""
    for name, body in jobs.items():
        idle = skipped or _skipped(_condition(body)) is True
        called = str(body.get("uses") or "")
        if called.startswith(CALLED):
            workflow = workflows.get(called.removeprefix(CALLED)) or {}
            yield from _jobs(workflows, workflow.get("jobs") or {}, f"{prefix}{name}/", idle)
        else:
            yield f"{prefix}{name}", body, idle


def steps(workflows: Workflows) -> list[Step]:
    """Return every step that runs a command in the Tests workflow and in the workflows its jobs call."""
    found: list[Step] = []
    for job, body, idle in _jobs(workflows, (workflows.get(WORKFLOW.name) or {}).get("jobs") or {}):
        silent = _ignored(body)
        entries = cast("Sequence[Mapping[str, Any]]", body.get("steps") or ())
        for step in entries:
            run = str(step.get("run") or "")
            if not run:
                continue
            title = "-".join(WORD.findall(str(step.get("name") or run.splitlines()[0]).lower()))
            name = str(step.get("id") or title)
            found.append(Step(job, name, title, _condition(step), silent or _ignored(step), idle, _calls(run)))
    return found


def _skipped(condition: str) -> bool | None:
    """Return whether a gate run skips a step on its condition, None when the condition cannot be read."""
    try:
        return not expressions.holds(condition, GATE_RUN)
    except ValueError:
        return None


def _loss(was: Step, now: Step) -> str:
    """Return what the step lost against its base, empty when it still grades what it graded."""
    if now.ignored and not was.ignored:
        return "got continue-on-error, so its failure is ignored"
    if not was.calls <= now.calls:
        return f"no longer calls {', '.join(sorted(was.calls - now.calls))}"
    if now.idle and not was.idle:
        return "is in a job a gate run skips"
    if now.condition != was.condition and not _skipped(was.condition):
        skipped = _skipped(now.condition)
        if skipped is None:
            return f"has a new condition no gate run can be read from: {now.condition}"
        if skipped:
            return f"is skipped in a gate run by its new condition: {now.condition}"
    return ""


def _losses(base: Sequence[Step], head: Sequence[Step]) -> dict[Key, str]:
    known = {step.key for step in base}
    held = {step.key: step for step in head}
    new = [step for step in head if step.key not in known]
    found: dict[Key, str] = {}
    for was in base:
        if was.job.partition("/")[0] not in STATIC_JOBS or not was.calls:
            continue
        named = any("." in call or "/" in call for call in was.calls)
        moved = [step for step in new if was.calls <= step.calls and (named or was.title == step.title)]
        candidates = [*([held[was.key]] if was.key in held else []), *moved]
        losses = [_loss(was, now) for now in candidates] or ["is gone"]
        if all(losses):
            found[was.key] = losses[0]
    return found


def _records(text: str) -> tuple[set[Key], list[str]]:
    try:
        entries = json.loads(text)
    except ValueError as error:
        return set(), [f"{RECORDS} cannot be read: {error}"]
    if not isinstance(entries, list):
        return set(), [f"{RECORDS} must be a list of records"]
    found, problems = set[Key](), list[str]()
    for entry in cast("list[Any]", entries):
        fields = cast("dict[str, Any]", entry) if isinstance(entry, dict) else {}
        if fields.keys() != FIELDS or not all(isinstance(value, str) and value.strip() for value in fields.values()):
            problems.append(
                f"{RECORDS} holds a record that must fill in {', '.join(sorted(FIELDS))}: {json.dumps(entry)}"
            )
        else:
            found.add((fields["job"], fields["step"]))
    return found, problems


def _stands(key: Key, base: Mapping[Key, Step], head: Mapping[Key, Step], old: bool) -> bool:
    """Return whether a record names a step the head holds whole: any step for a new record, and for one the base
    already had a step that came back, since a step silenced in an earlier release keeps its record."""
    if key not in head:
        return False
    return not old or key not in base or bool(_loss(head[key], base[key]))


def lost(
    base: Workflows, head: Workflows, records: str = "[]", base_records: str = "[]"
) -> tuple[list[str], list[str]]:
    """Return one line per record that is malformed, and one per check step the head lost against the base with no
    record and per record of a step that still stands."""
    recorded, problems = _records(records)
    before, _ = _records(base_records)
    was, now = steps(base), steps(head)
    losses = _losses(was, now)
    held = {step.key: step for step in was}, {step.key: step for step in now}
    standing = sorted(key for key in recorded - losses.keys() if _stands(key, *held, key in before))
    return problems, [
        *(f"{job}/{step} still stands, so its record in {RECORDS} goes" for job, step in standing),
        *(
            f"{job}/{step} {loss}. Keep the check, or add this record to {RECORDS} with its task and reason filled in: "
            f"{json.dumps({'job': job, 'step': step, 'task': '', 'reason': ''})}"
            for (job, step), loss in losses.items()
            if (job, step) not in recorded
        ),
    ]


def _read(tree: Path) -> str:
    path = tree / RECORDS
    return path.read_text() if path.is_file() else "[]"


def main(argv: Sequence[str] | None = None) -> int:
    """Grade the head tree against the base tree: 1 refuses a loss or a malformed record, 2 is an error of the check
    itself. --report names a loss and lets it through."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("--report", action="store_true")
    options = parser.parse_args(argv)
    base, head = options.base, options.head
    try:
        for tree in (base, head):
            if not (tree / WORKFLOW).is_file():
                raise FileNotFoundError(f"the tree {tree} holds no {WORKFLOW}, so no check step can be compared")
        problems, losses = lost(ci_wiring.load(base), ci_wiring.load(head), _read(head), _read(base))
    except Exception as error:
        said = " ".join(f"{type(error).__name__}: {error}".split())
        print(f"::error::The check of dropped steps failed itself and names no dropped step: {said}")
        return 2
    for line in problems:
        print(f"::error::{line}")
    for line in losses:
        print(f"::{'warning' if options.report else 'error'}::{line}")
    print(f"check steps: {len(losses)} lost without a record, {len(problems)} malformed records", file=sys.stderr)
    return int(bool(problems or losses and not options.report))


if __name__ == "__main__":
    sys.exit(main())
