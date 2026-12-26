"""Caller compatibility report of the protected executor.

Reads every job of every workflow and grades what a public runner job needs against what a job carrier holds: its
runner class, permission profile, named secrets, services, minutes, outputs, shells, actions and step deadlines. A
job behind the executor is graded through its job composite, any other public job as its composite would be. No job
is left out: hosted, admitted and local reusable jobs are listed under their kind, and a runner or remote call the
report cannot read is a problem. A composite action step takes no deadline, so a deadline is held only where a
script or a composite that ends by itself enforces it. A caller migration reads the JSON form; any problem exits 1.
"""

import argparse
import json
import re
from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from scripts.ci_executor import CARRIERS, OUTPUTS, is_candidate
from scripts.ci_executor.authority import PROFILES, TOKEN, profile_of
from scripts.ci_executor.budgets import parse_budget
from scripts.ci_executor.carriers import MINUTES, SERVED, discover
from scripts.ci_executor.report import OWN, REFERENCE
from scripts.ci_executor.services import SHAPES, service
from scripts.ci_executor.steps import NATIVE_ACTIONS
from scripts.ci_executor.transfer import EXPRESSION
from scripts.ci_runner_trust import (
    CLASS_POOLS,
    DOCKER_OUTPUT,
    DOCKER_POOLS,
    EXECUTOR_FILE,
    HOSTED,
    QUEUE_POOLS,
    covers,
    executor_call,
)

LABEL = re.compile(r"anton-oss[A-Za-z0-9_.-]*")
LOCAL = re.compile(r"\./((?:[A-Za-z0-9_.-]+/)*?)(\.github/actions/[A-Za-z0-9_/-]+)")
LOCAL_WORKFLOW = "./.github/workflows/"
SHELLS = frozenset({"bash", "bash -e {0}"})
SCRIPT = "actions/github-script@v7"
ACTIONS = NATIVE_ACTIONS | {
    SCRIPT,
    "actions/cache@v4",
    "actions/checkout@v4",
    "actions/create-github-app-token@v3.2.0",
    "docker/build-push-action@v6",
}
SELF_BOUNDED = frozenset(f".github/actions/{name}" for name in ("browser-cache", "nats-server", "pattern-download"))
DEADLINE = "timeout-minutes"
JOB_KEYS = frozenset(
    {
        *("name", "if", "needs", "strategy", "concurrency", "permissions"),
        *("runs-on", "steps", "outputs", "services", "env", DEADLINE),
    }
)
STEP_KEYS = frozenset(
    {"id", "name", "if", "run", "shell", "env", "working-directory", "uses", "with", "continue-on-error"}
)
Node = Mapping[Any, Any]
Kind = Literal["admitted", "carried", "direct", "hosted", "nested", "unresolved"]


@dataclass(frozen=True)
class Requirement:
    job: str
    kind: Kind
    recipe: str | None = None
    pool: str | None = None
    profile: str | None = None
    secrets: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    minutes: str | None = None
    outputs: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tree:
    workflows: Mapping[str, Node]
    jobs: Mapping[str, Node]
    composites: Collection[str]


def _mapping(node: object) -> dict[Any, Any]:
    return cast(dict[Any, Any], node) if isinstance(node, dict) else {}


def _names(node: object) -> tuple[str, ...]:
    return tuple(sorted(str(name) for name in _mapping(node)))


def _steps(node: Node) -> list[dict[Any, Any]]:
    steps = node.get("steps")
    return [_mapping(step) for step in cast(list[Any], steps)] if isinstance(steps, list) else []


def _identity(step: Node) -> str:
    uses = str(step.get("uses", ""))
    match = LOCAL.fullmatch(uses)
    return match[2] if match else uses


def _source_problem(step: Node, earlier: Sequence[Node]) -> str | None:
    match = LOCAL.fullmatch(str(step.get("uses", "")))
    folder = match[1].rstrip("/") if match else ""
    named = rf"(?<![A-Za-z0-9_.-]){re.escape(folder)}(?![A-Za-z0-9_-])"
    if not folder or re.search(named, json.dumps(earlier, default=str)):
        return None
    return f"no earlier step checks out {folder}"


def _actions(steps: Sequence[Node]) -> tuple[str, ...]:
    return tuple(sorted({_identity(step) for step in steps if "uses" in step}))


def _budget_problem(value: object) -> str | None:
    try:
        parse_budget(value)
    except ValueError as error:
        return str(error)
    return None


def _deadline_problems(step: Node) -> Iterator[str]:
    if DEADLINE not in step:
        return
    if problem := _budget_problem(step[DEADLINE]):
        yield problem
    uses = _identity(step)
    if "run" not in step and uses != SCRIPT and uses not in SELF_BOUNDED:
        yield f"a job composite cannot hold the deadline of {uses}"


def _step_problems(step: Node, composites: Collection[str]) -> Iterator[str]:
    uses = _identity(step)
    if uses and uses not in ACTIONS and uses not in composites:
        yield f"action {uses} has no carrier"
    if step.get("shell", "bash") not in SHELLS:
        yield f"shell {step['shell']} has no carrier"
    for key in _names({key: None for key in step if key not in STEP_KEYS}):
        yield f"step key {key} has no carrier"


def _title(step: Node, index: int) -> str:
    return f"step {step.get('name') or step.get('id') or index}"


def _composite_problems(steps: Sequence[Node], tree: Tree) -> Iterator[str]:
    for index, step in enumerate(steps):
        found = [*_step_problems(step, tree.composites), _source_problem(step, steps[:index])]
        yield from (f"{_title(step, index)}: {problem}" for problem in found if problem)


def _direct_problems(steps: Sequence[Node], tree: Tree) -> Iterator[str]:
    yield from _composite_problems([{k: v for k, v in step.items() if k != DEADLINE} for step in steps], tree)
    for index, step in enumerate(steps):
        yield from (f"{_title(step, index)}: {problem}" for problem in _deadline_problems(step))


def _output_problems(outputs: Sequence[str]) -> list[str]:
    return [f"output {name} is not one the executor returns" for name in outputs if name not in OUTPUTS]


def _service_problems(services: Node) -> list[str]:
    return [
        f"service {name} is not a carried shape"
        for name, shape in services.items()
        if name not in SHAPES or service(name).rendered() != shape
    ]


def _recipe(secrets: Sequence[str], services: Sequence[str]) -> str | None:
    fitting = [
        (len(held.secrets), len(SERVED.get(name, ())), name)
        for name, held in CARRIERS.items()
        if set(secrets) <= held.secrets and set(services) <= set(SERVED.get(name, ()))
    ]
    return min(fitting)[2] if fitting else None


def _pool(runner: object) -> str | None:
    labels = set(LABEL.findall(json.dumps(runner, default=str)))
    labels -= {queue for label, queue in QUEUE_POOLS.items() if label in labels}
    if isinstance(runner, str) and f"{DOCKER_OUTPUT} == 'true'" in runner:
        labels -= {docker for batch, docker in DOCKER_POOLS.items() if labels == {batch, docker}}
    return next((name for name, label in CLASS_POOLS.items() if labels == {label}), None)


def _direct(key: str, job: Node, workflow: Node, tree: Tree) -> Requirement:
    granted = job.get("permissions", workflow.get("permissions"))
    secrets = tuple(sorted(set(cast(list[str], REFERENCE.findall(json.dumps(job, default=str)))) - {TOKEN}))
    services = _names(job.get("services"))
    outputs = _names(job.get("outputs"))
    own = [name for name in secrets if name in OWN.get(key, ())]
    recipe = _recipe([name for name in secrets if name not in own], services)
    profile, pool = profile_of(granted), _pool(job.get("runs-on"))
    budget = _budget_problem(job.get(DEADLINE))
    checks = (
        (pool is not None, "its runner is not one class pool"),
        (profile is not None, "its permissions have no protected profile"),
        (covers(granted, PROFILES["read"]), "its permissions do not grant the executor contents read"),
        (recipe is not None, f"no job carrier holds {', '.join((*secrets, *services))}"),
        (not own, f"{', '.join(own)} belongs to this job alone and has no carrier"),
        ("defaults" not in workflow, "workflow defaults do not reach a job composite"),
        (budget is None, f"minutes: {budget}"),
    )
    return Requirement(
        job=key,
        kind="direct",
        recipe=recipe,
        pool=pool,
        profile=profile,
        secrets=secrets,
        services=services,
        minutes=str(job.get(DEADLINE, parse_budget(None).minutes)),
        outputs=outputs,
        actions=_actions(_steps(job)),
        problems=(
            *(message for held, message in checks if not held),
            *(f"job key {name} has no carrier" for name in _names({k: None for k in job if k not in JOB_KEYS})),
            *_output_problems(outputs),
            *_service_problems(_mapping(job.get("services"))),
            *_direct_problems(_steps(job), tree),
        ),
    )


def _context(command: str) -> dict[Any, Any]:
    try:
        return _mapping(json.loads(EXPRESSION.sub("null", command)))
    except ValueError:
        return {}


def _carried(key: str, job: Node, workflow: Node, tree: Tree) -> Requirement:
    called = _mapping(job.get("with"))
    if not executor_call(dict(job)):
        return Requirement(key, "carried", problems=("its executor call does not match a recipe's inputs and secrets",))
    recipe, pool = str(called.get("recipe", "command")), str(called["pool"])
    profile = profile_of(job.get("permissions", workflow.get("permissions")))
    if recipe not in CARRIERS:
        return Requirement(key, "carried", recipe, pool, profile)
    context = _context(called["command"])
    action = _mapping(tree.jobs.get(str(context.get("job"))))
    minutes = context.get("minutes")
    secrets = tuple(name for name in _names(action.get("inputs")) if name != "context")
    outputs = _names(action.get("outputs"))
    steps = _steps(_mapping(action.get("runs")))
    checks = (
        (bool(action), "its context names no job composite"),
        (profile is not None, "its permissions have no protected profile"),
        (isinstance(minutes, int) and 1 <= minutes <= MINUTES, f"minutes: a carried job runs from 1 to {MINUTES}"),
        (set(secrets) <= CARRIERS[recipe].secrets, f"{recipe} does not hold {', '.join(secrets)}"),
    )
    return Requirement(
        job=key,
        kind="carried",
        recipe=recipe,
        pool=pool,
        profile=profile,
        secrets=secrets,
        services=SERVED.get(recipe, ()),
        minutes=None if minutes is None else str(minutes),
        outputs=outputs,
        actions=_actions(steps),
        problems=(
            *(message for held, message in checks if not held),
            *_output_problems(outputs),
            *_composite_problems(steps, tree),
        ),
    )


def _requirement(key: str, job: Node, workflow: Node, tree: Tree) -> Requirement:
    uses, runner = str(job.get("uses", "")), job.get("runs-on")
    if uses.startswith(LOCAL_WORKFLOW):
        known = uses.removeprefix(LOCAL_WORKFLOW) in tree.workflows
        return Requirement(key, "nested", problems=() if known else (f"{uses} is not in the tree",))
    if uses.partition("@")[0].endswith(f"/{EXECUTOR_FILE}"):
        return _carried(key, job, workflow, tree)
    if key.startswith(f"{EXECUTOR_FILE}/") and is_candidate(workflow):
        return Requirement(key, "admitted")
    if LABEL.search(json.dumps(runner, default=str)):
        return _direct(key, job, workflow, tree)
    if runner == HOSTED:
        return Requirement(key, "hosted")
    return Requirement(key, "unresolved", problems=(f"the report cannot read where {uses or runner} runs",))


def requirements(tree: Tree) -> list[Requirement]:
    found: list[Requirement] = []
    for file, workflow in sorted(tree.workflows.items()):
        jobs = _mapping(workflow.get("jobs"))
        if not jobs:
            found.append(Requirement(file, "unresolved", problems=("the report cannot read its jobs",)))
        found += [_requirement(f"{file}/{name}", _mapping(job), workflow, tree) for name, job in sorted(jobs.items())]
    return found


def read(root: Path) -> Tree:
    folder = root / ".github"
    files = [path for path in (folder / "workflows").iterdir() if path.suffix in (".yml", ".yaml")]
    return Tree(
        workflows={path.name: _mapping(yaml.safe_load(path.read_text())) for path in files},
        jobs=discover(root),
        composites=frozenset(
            path.parent.relative_to(root).as_posix() for path in (folder / "actions").rglob("action.yml")
        ),
    )


def lines(found: Sequence[Requirement]) -> list[str]:
    kinds = Counter(entry.kind for entry in found)
    gaps = [f"{entry.job}: {problem}" for entry in found for problem in entry.problems]
    return [
        f"Caller compatibility: {len(found)} jobs, {len(gaps)} unsupported features",
        *(f"{kind}: {count} jobs" for kind, count in sorted(kinds.items())),
        *(f"::error::{gap}" for gap in gaps),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--json", action="store_true", help="print one record per job for a caller migration")
    args = parser.parse_args(argv)
    found = requirements(read(args.root))
    print(json.dumps([asdict(entry) for entry in found], indent=2) if args.json else "\n".join(lines(found)))
    return int(any(entry.problems for entry in found))


if __name__ == "__main__":
    raise SystemExit(main())
