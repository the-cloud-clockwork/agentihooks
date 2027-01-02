import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

from scripts.ci_runner_trust import ADMITTED_RUNNER, CLASS_POOLS, EXECUTOR_SECRETS, LEVELS

PROFILES: dict[str, dict[str, str]] = {
    "read": {"contents": "read"},
    "read-actions": {"actions": "read", "contents": "read"},
    "read-checks": {"actions": "read", "checks": "read", "contents": "read"},
    "read-pull-requests": {"actions": "read", "contents": "read", "pull-requests": "read"},
    "dispatch": {"actions": "write"},
    "write-actions": {"actions": "write", "contents": "read"},
    "write-checks": {"checks": "write", "contents": "read"},
    "write-contents": {"contents": "write"},
    "write-issues": {"contents": "read", "issues": "write"},
    "write-packages": {"contents": "read", "packages": "write"},
    "publish-charts": {"actions": "read", "checks": "read", "contents": "read", "packages": "write"},
    "publish-pages": {"contents": "read", "id-token": "write", "pages": "write"},
}
APP_PROFILES: dict[str, dict[str, str]] = {"lab-flake-checks": {"contents": "read", "checks": "read"}}
CALLER = "caller"
APPS = {"TCC_CI_CLIENT_ID": "TCC_CI_APP_PRIVATE_KEY", "AGENTICORE_APP_ID": "AGENTICORE_APP_PRIVATE_KEY"}
SECRETS = frozenset(
    {
        *APPS,
        *APPS.values(),
        "CF_ACCESS_CLIENT_ID",
        "CF_ACCESS_CLIENT_SECRET",
        "CHANGELOG_LITELLM_KEY",
        "DOCS_SANITY_KEYWORDS",
        "SONAR_HOST_URL",
        "SONAR_READ_TOKEN",
        "SONAR_TOKEN",
    }
)
TOKEN = "GITHUB_TOKEN"
ADMISSION = "admission"
ADMITTED_POOLS = tuple(sorted(set(CLASS_POOLS.values())))


def _admits(pools: tuple[str, ...]) -> str:
    listed = json.dumps(list(pools), separators=(",", ":"))
    return f"contains(fromJSON('{listed}'), needs.admission.outputs.runner)"


TRUSTED = _admits(ADMITTED_POOLS)
ADMISSION_OUTPUTS = {
    **{name: "${{ steps.admit.outputs." + name + " }}" for name in ("runner", "repository", "commit")},
    **{name: "${{ steps.select.outputs." + name + " }}" for name in ("recipe", "base", "minutes")},
}
ADMISSION_BINDINGS = sorted(
    (secret, f"steps.token.with.{target}") for secret, target in zip(EXECUTOR_SECRETS, ("client-id", "private-key"))
)
ADMISSION_SCOPE = {"permission-contents": "read", "permission-members": "read", "permission-pull-requests": "read"}
MINT = "actions/create-github-app-token@"
MENTION = re.compile(r"\bsecrets\b|\bgithub\.token\b", re.IGNORECASE)
EXACT = re.compile(r"\$\{\{ (?:secrets\.([A-Za-z_][A-Za-z0-9_]*)|github\.token) \}\}")
Route = tuple[str | int, ...]


LAB_FLAKE_SECRETS = frozenset({"CI_LAB_FLAKES_ACCESS_KEY", "CI_LAB_FLAKES_SECRET_KEY"})
LAB_FLAKE_GUARD = (
    "github.event_name == 'workflow_dispatch'"
    " && github.repository == 'the-cloud-clockwork/agentihooks'"
    " && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
    ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor)'
    ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor)'
)


def lab_flakes_allowed(name: str, job: Mapping[Any, Any]) -> bool:
    if name != "test.yml/flake-budget":
        return False
    steps = _steps(job)
    checkout = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
    if len(checkout) != 1 or checkout[0].get("with") != {
        "ref": "${{ github.ref == 'refs/heads/dev' && github.event.inputs.head || github.sha }}",
        "persist-credentials": False,
    }:
        return False
    exports = [
        step
        for step in steps
        if step.get("if") == LAB_FLAKE_GUARD and "CI_LAB_MINIO_ACCESS_KEY" in _mapping(step.get("env"))
    ]
    if len(exports) != 1:
        return False
    export = exports[0]
    env = _mapping(export.get("env"))
    expected = {
        "CI_LAB_MINIO_ACCESS_KEY": "${{ secrets.CI_LAB_FLAKES_ACCESS_KEY }}",
        "CI_LAB_MINIO_SECRET_KEY": "${{ secrets.CI_LAB_FLAKES_SECRET_KEY }}",
    }
    if any(env.get(key) != value for key, value in expected.items()):
        return False
    index = steps.index(export)
    references = {
        route: text for route, text in _strings(job, ()) if any(secret in text for secret in LAB_FLAKE_SECRETS)
    }
    return references == {("steps", index, "env", key): value for key, value in expected.items()}


@dataclass(frozen=True)
class Binding:
    secret: str
    place: str


@dataclass(frozen=True)
class Authority:
    profile: str = "read"
    secrets: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.profile not in (CALLER, *PROFILES):
            raise ValueError(f"{self.profile} is not a protected permission profile")
        if not self.secrets <= SECRETS:
            raise ValueError(f"{', '.join(sorted(self.secrets - SECRETS))} is outside the named secret catalogue")

    @property
    def permissions(self) -> dict[str, str]:
        return dict(PROFILES.get(self.profile, {}))

    @property
    def privileged(self) -> bool:
        return "write" in self.permissions.values() or bool(self.secrets)


def _mapping(node: object) -> dict[Any, Any]:
    return cast(dict[Any, Any], node) if isinstance(node, dict) else {}


def _strings(node: object, route: Route) -> Iterator[tuple[Route, str]]:
    if isinstance(node, str):
        yield route, node
    elif isinstance(node, dict):
        for key, value in cast(dict[Any, Any], node).items():
            yield from _strings(value, (*route, str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(cast(list[Any], node)):
            yield from _strings(value, (*route, index))


def _steps(job: Mapping[Any, Any]) -> list[dict[Any, Any]]:
    steps = job.get("steps")
    return [_mapping(step) for step in cast(list[Any], steps)] if isinstance(steps, list) else []


def _place(job: Mapping[Any, Any], route: Route) -> str:
    parts = [str(part) for part in route]
    if len(route) > 1 and route[0] == "steps" and isinstance(route[1], int):
        parts[1] = str(_steps(job)[route[1]].get("id") or route[1])
    return ".".join(parts)


def _references(job: Mapping[Any, Any]) -> tuple[list[Binding], list[str]]:
    bindings: list[Binding] = []
    stray: list[str] = []
    for route, text in _strings(job, ()):
        if MENTION.search(text) is None:
            continue
        match = EXACT.fullmatch(text)
        if match and len(route) == 4 and route[0] == "steps" and route[2] in ("env", "with"):
            bindings.append(Binding(match.group(1) or TOKEN, _place(job, route)))
        else:
            stray.append(_place(job, route))
    return bindings, stray


def profile_of(permissions: object) -> str | None:
    return next((name for name, profile in PROFILES.items() if permissions == profile), None)


def authority_of(job: Mapping[Any, Any], inherited: object) -> Authority | None:
    granted = job.get("permissions", inherited)
    profile = CALLER if granted is None else profile_of(granted)
    secrets = frozenset(binding.secret for binding in _references(job)[0]) - {TOKEN}
    if profile is None or not secrets <= SECRETS:
        return None
    return Authority(profile, secrets)


def guard(condition: str) -> str:
    return "${{ (" + condition.removeprefix("${{ ").removesuffix(" }}") + ") && " + TRUSTED + " }}"


def _enclosed(text: str) -> bool:
    depth = 0
    quoted = False
    for index, char in enumerate(text):
        if char == "'":
            quoted = not quoted
        elif char in "()" and not quoted:
            depth += 1 if char == "(" else -1
            if depth == 0 and index < len(text) - 1:
                return False
    return text.startswith("(") and depth == 0 and not quoted


def _guarded(condition: object) -> bool:
    if not isinstance(condition, str):
        return False
    body = condition[4:-3] if condition.startswith("${{ ") and condition.endswith(" }}") else condition
    head = body.removesuffix(" && " + TRUSTED)
    return body == TRUSTED or (head != body and _enclosed(head))


def _behind_guard(job: Mapping[Any, Any]) -> bool:
    needs = job.get("needs")
    after = needs == ADMISSION or (isinstance(needs, list) and ADMISSION in cast(list[Any], needs))
    return after and job.get("runs-on") == ADMITTED_RUNNER and _guarded(job.get("if"))


def _named(value: object) -> str | None:
    match = EXACT.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) if match else None


def _minted(step: Mapping[Any, Any], held: Authority | None, permissions: Mapping[str, str] | None = None) -> bool:
    inputs = _mapping(step.get("with"))
    scope = {
        str(key).removeprefix("permission-"): value
        for key, value in inputs.items()
        if str(key).startswith("permission-")
    }
    pair = (_named(inputs.get("client-id", inputs.get("app-id"))), _named(inputs.get("private-key")))
    granted = permissions if permissions is not None else held.permissions if held else {}
    return (
        bool(scope)
        and all(
            isinstance(level, str) and level in LEVELS and LEVELS[level] <= LEVELS.get(granted.get(name, ""), 0)
            for name, level in scope.items()
        )
        and pair in APPS.items()
    )


def _admission_problems(job: Mapping[Any, Any], bindings: list[Binding]) -> list[str]:
    outputs = _mapping(job.get("outputs"))
    token = next((step for step in _steps(job) if step.get("id") == "token"), dict[Any, Any]())
    scope = {
        str(key): value for key, value in _mapping(token.get("with")).items() if str(key).startswith("permission-")
    }
    reached = [_place(job, route) for route, text in _strings(job, ()) if "steps.token." in text]
    checks = (
        (outputs.items() <= ADMISSION_OUTPUTS.items(), "admission outputs only its decision and its selected recipe"),
        (
            sorted((binding.secret, binding.place) for binding in bindings) == ADMISSION_BINDINGS,
            "admission binds only the App pair to its token step",
        ),
        (scope == ADMISSION_SCOPE, "the admission token stays read only"),
        (reached == ["steps.admit.env.GH_TOKEN"], "the admission token reaches only the admission decision"),
    )
    return [f"{ADMISSION}: {message}" for held, message in checks if not held]


def _execution_problems(name: str, job: Mapping[Any, Any], held: Authority | None) -> list[str]:
    problems: list[str] = []
    if (held is None or held.privileged) and not _behind_guard(job):
        problems.append(f"{name}: secret or write authority runs only behind the trusted admission guard")
    profile = APP_PROFILES["lab-flake-checks"] if lab_flakes_allowed(name, job) else None
    if not all(
        _minted(step, held, profile if step.get("if") == LAB_FLAKE_GUARD and step.get("id") == "app-token" else None)
        for step in _steps(job)
        if str(step.get("uses", "")).startswith(MINT)
    ):
        problems.append(
            f"{name}: an execution App token comes from an existing App pair and names permissions within its profile"
        )
    return problems


def _job_problems(name: str, job: Mapping[Any, Any], inherited: object, declared: frozenset[str]) -> list[str]:
    if "uses" in job:
        return [f"{name}: protected execution makes no nested reusable call"]
    bindings, stray = _references(job)
    granted = job.get("permissions", inherited)
    problems: list[str] = (
        []
        if profile_of(granted) or (granted is None and name != ADMISSION)
        else [f"{name}: its permissions are not a protected profile"]
    )
    problems += [f"{name}: secrets reach only a step env or input by exact reference at {place}" for place in stray]
    problems += [
        f"{name}: {binding.secret} is not declared by the protected workflow"
        for binding in bindings
        if binding.secret not in declared | {TOKEN}
    ]
    if name == ADMISSION:
        return problems + _admission_problems(job, bindings)
    return problems + _execution_problems(name, job, authority_of(job, inherited))


def contract_problems(contract: Mapping[Any, Any]) -> list[str]:
    workflow = {"on" if key is True else key: value for key, value in contract.items()}
    declared = frozenset(
        str(name) for name in _mapping(_mapping(_mapping(workflow.get("on")).get("workflow_call")).get("secrets"))
    )
    inherited = workflow.get("permissions")
    problems: list[str] = (
        [] if inherited in (None, PROFILES["read"]) else ["workflow: the workflow token defaults to the read profile"]
    )
    problems += [f"workflow: {name} is outside the named secret catalogue" for name in sorted(declared - SECRETS)]
    problems += [
        "workflow: secrets reach only a step env or input by exact reference at "
        + ".".join(str(part) for part in route)
        for route, text in _strings({key: value for key, value in workflow.items() if key != "jobs"}, ())
        if MENTION.search(text)
    ]
    for name, job in _mapping(workflow.get("jobs")).items():
        problems += _job_problems(str(name), _mapping(job), inherited, declared)
    return problems


def authorized(contract: dict[str, Any], authorities: Mapping[str, Authority]) -> dict[str, Any]:
    jobs = cast(dict[str, dict[str, Any]], contract["jobs"])
    declared = cast(dict[str, Any], contract["on"]["workflow_call"]["secrets"])
    for name, held in authorities.items():
        if held.profile != CALLER:
            jobs[name]["permissions"] = held.permissions
        if held.privileged:
            jobs[name]["if"] = guard(str(jobs[name]["if"]))
        declared.update({secret: {"required": False} for secret in sorted(held.secrets)})
    problems = contract_problems(contract) + [
        f"{name}: its steps hold other secrets than its recipe declares"
        for name, held in authorities.items()
        if authority_of(jobs[name], contract.get("permissions")) != held
    ]
    if problems:
        raise ValueError("; ".join(problems))
    return contract
