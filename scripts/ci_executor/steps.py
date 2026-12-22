import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from .authority import Authority
from .budgets import Budget
from .services import Service, check_services
from .state import StepState, check_env, check_values, job_outputs, native
from .transfer import NATIVE as TRANSFERS
from .transfer import SHAPES as TRANSFER_SHAPES
from .transfer import check as check_transfer

Scalar = str | bool | int | float
NATIVE_ACTIONS = (
    frozenset(
        {
            "actions/setup-python@v5",
            "astral-sh/setup-uv@v10.2.0",
            "azure/setup-helm@v4",
            "docker/setup-buildx-action@v3",
            "docker/login-action@v3",
        }
    )
    | TRANSFERS
)
CHECKOUT_OPTIONS = frozenset(
    {
        "fetch-depth",
        "fetch-tags",
        "filter",
        "sparse-checkout",
        "sparse-checkout-cone-mode",
        "submodules",
        "lfs",
        "clean",
        "show-progress",
        "set-safe-directory",
    }
)


class Revision(StrEnum):
    HEAD = "head"
    BASE = "base"
    PROTECTED = "protected"


@dataclass(frozen=True)
class RunStep:
    run: str
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    shell: str = "bash"
    working_directory: str = "source"
    state: StepState = field(default_factory=StepState)


@dataclass(frozen=True)
class ActionStep:
    uses: str
    inputs: Mapping[str, Scalar] = field(default_factory=dict[str, Scalar])
    revision: Revision | None = None
    checkout: str = ""
    state: StepState = field(default_factory=StepState)


@dataclass(frozen=True)
class CheckoutStep:
    revision: Revision
    path: str
    options: Mapping[str, Scalar] = field(default_factory=dict[str, Scalar])


@dataclass(frozen=True)
class Recipe:
    name: str
    steps: tuple[RunStep | ActionStep | CheckoutStep, ...]
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    outputs: Mapping[str, str] = field(default_factory=dict[str, str])
    authority: Authority = field(default_factory=Authority)
    budget: Budget = Budget()
    services: tuple[Service, ...] = ()
    source: Mapping[str, Scalar] = field(default_factory=dict[str, Scalar])
    restored: bool = False


def _path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or not path.parts
        or path.is_absolute()
        or path.as_posix() != value
        or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) or part in {".", ".."} for part in path.parts)
    ):
        raise ValueError(f"Invalid recipe path: {value}")
    return value


def _source(revision: object) -> tuple[str, str]:
    if not isinstance(revision, Revision):
        raise ValueError("A checkout needs an explicit revision")
    if revision == Revision.PROTECTED:
        return "the-cloud-clockwork/agentihooks", "${{ job.workflow_sha }}"
    field = "commit" if revision == Revision.HEAD else "base"
    return "${{ needs.admission.outputs.repository }}", "${{ needs.admission.outputs." + field + " }}"


def _checkout(step: CheckoutStep) -> list[dict[str, Any]]:
    repository, revision = _source(step.revision)
    if set(step.options) - CHECKOUT_OPTIONS:
        raise ValueError("Checkout options cannot replace source identity or credentials")
    return [
        {
            "uses": "actions/checkout@v4",
            "with": {
                **step.options,
                "repository": repository,
                "ref": revision,
                "path": step.path,
                "persist-credentials": False,
            },
        },
        {
            "run": 'test "$(git rev-parse HEAD)" = "$ADMITTED"',
            "env": {"ADMITTED": revision},
            "working-directory": step.path,
        },
    ]


def _action(step: ActionStep, checkouts: Mapping[str, Revision]) -> dict[str, Any]:
    if step.uses.startswith("./"):
        local = step.uses[2:]
        if "${{" in local or not local.startswith((".github/actions/", "tests/fixtures/ci_executor/")):
            raise ValueError("Local action paths must name a reviewed composite")
        _path(local.removeprefix(".github/"))
        if not isinstance(step.revision, Revision) or step.revision == Revision.BASE:
            raise ValueError("Local actions need an explicit admitted or protected revision")
        if checkouts.get(step.checkout) != step.revision:
            raise ValueError("The local action source was not checked out at its declared revision")
        uses = f"./{step.checkout}/{local}"
    else:
        if step.uses not in NATIVE_ACTIONS or step.revision is not None or step.checkout:
            raise ValueError("Unknown native action identity or source override")
        uses = step.uses
    check_transfer(step.uses.removeprefix("./"), step.inputs, step.revision in (None, Revision.PROTECTED))
    return {"uses": uses, "with": dict(step.inputs)}


def _held(authority: Authority) -> frozenset[str]:
    return frozenset({"github.actor", "secrets.GITHUB_TOKEN", *("secrets." + name for name in authority.secrets)})


def _run(step: RunStep, seen: set[str], held: frozenset[str], services: frozenset[str]) -> dict[str, Any]:
    path = _path(step.working_directory)
    if path != "source" and not path.startswith("source/"):
        raise ValueError("Run steps must keep the guarded execution root")
    if "${{" in step.run:
        raise ValueError("Run scripts take caller and step values only through env")
    check_env(step.env)
    check_values(step.env.values(), seen, held, services)
    keys = native(step.state, seen)
    return keys | {"run": step.run, "env": dict(step.env), "shell": step.shell, "working-directory": path}


def _service_tokens(services: tuple[Service, ...]) -> frozenset[str]:
    """Every value expression token a recipe's declared services allow: a name for its id or network, and
    name.port for each of its own declared container ports."""
    return frozenset(
        {
            *(entry.name for entry in services),
            *(f"{entry.name}.{port.rpartition(':')[2]}" for entry in services for port in entry.ports),
        }
    )


def render_steps(recipe: Recipe) -> list[dict[str, Any]]:
    checkouts = {"source": Revision.HEAD}
    source = _checkout(CheckoutStep(Revision.HEAD, "source", recipe.source))
    steps = [*source]
    seen: set[str] = set()
    held = _held(recipe.authority)
    services = _service_tokens(recipe.services)
    for step in recipe.steps:
        if isinstance(step, CheckoutStep):
            path = _path(step.path)
            if any(
                path == root or path.startswith(root + "/") or root.startswith(path + "/")
                for root in (*checkouts, "policy")
            ):
                raise ValueError("A checkout cannot replace policy, execution or another checkout")
            steps.extend(_checkout(step))
            checkouts[path] = step.revision
        elif isinstance(step, ActionStep):
            if step.uses.removeprefix("./") not in TRANSFER_SHAPES:
                check_values(step.inputs.values(), seen, held, services)
            steps.append(native(step.state, seen) | _action(step, checkouts))
        else:
            steps.append(_run(step, seen, held, services))
    if recipe.restored:
        steps.append({"if": "always()", **source[0]})
    return steps


def render_job(recipe: Recipe) -> dict[str, Any]:
    """The job env, declared outputs, native steps and job services of one recipe; outputs read any step id the
    recipe declares."""
    steps = render_steps(recipe)
    check_env(recipe.env)
    check_values(recipe.env.values(), ())
    job: dict[str, Any] = {"env": dict(recipe.env)} if recipe.env else {}
    if recipe.services:
        job["services"] = check_services(recipe.services)
    if recipe.outputs:
        job["outputs"] = job_outputs(recipe.outputs, [step["id"] for step in steps if "id" in step])
    return job | {"steps": steps}
