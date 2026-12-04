import argparse
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

ACTORS = ".github/workflows/trusted-actors.json"
LOADER = "the-cloud-clockwork/agentihooks/.github/workflows/runner-trust.yml@dev"
POOLS = ("anton-oss", "anton-oss-light", "anton-oss-batch")
# The only org shared workflow known to place its job on the runner named by its runs_on input.
SHARED = "the-cloud-clockwork/.github/.github/workflows/semgrep-reusable.yml@main"
HOSTED_SHARED = frozenset({"the-cloud-clockwork/agentihooks/.github/workflows/docs-sanity.yml@main"})
QUEUE_POOLS = {"anton-oss": "anton-oss-queue"}
GUARD = (
    "github.event_name != 'pull_request_target' && "
    "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
    "contains(fromJSON(needs.runner-trust.outputs.actors), github.actor) && "
    "contains(fromJSON(needs.runner-trust.outputs.actors), github.triggering_actor) && "
    "(github.actor != fromJSON(needs.runner-trust.outputs.queue_actor) || github.event_name == 'merge_group' || "
    "(github.event_name == 'push' && github.ref == 'refs/heads/dev')) && "
    "(github.triggering_actor != fromJSON(needs.runner-trust.outputs.queue_actor) || github.event_name == 'merge_group' || "
    "(github.event_name == 'push' && github.ref == 'refs/heads/dev'))"
)
EXECUTOR_FILE = "protected-execution.yml"
EXECUTOR = f"the-cloud-clockwork/agentihooks/.github/workflows/{EXECUTOR_FILE}@refs/heads/main"
EXECUTOR_INPUTS = frozenset({"pool", "run", "fetch-depth", "timeout-minutes"})
ADMITTED_RUNNER = "${{ needs.admission.outputs.runner }}"
ORGANIZATION = "the-cloud-clockwork"
REPOSITORIES = frozenset({f"{ORGANIZATION}/agentihooks", f"{ORGANIZATION}/agentibrain-kernel"})
APPS = {"agenticore-app[bot]": 265009420, "tcc-main-ci[bot]": 339839781}
QUEUE_BOT = "github-merge-queue[bot]"
PROTECTED = ("refs/heads/dev", "refs/heads/main")
CLASS_POOLS = {"light": "anton-oss-light", "standard": "anton-oss", "batch": "anton-oss-batch"}
ACTOR_EVENTS = frozenset({"push", "workflow_dispatch", "schedule", "release", "repository_dispatch"})
HOSTED = "ubuntu-latest"
API = "https://api.github.com"
CALL_BUDGET = 32
CHAIN_LIMIT = 10
SHA = re.compile(r"[0-9a-f]{40}")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
Api = Callable[[str], tuple[int, Any]]


@dataclass(frozen=True)
class Source:
    event: str
    payload: dict[str, Any]
    repository: str
    sha: str
    ref: str
    actor: str
    triggering_actor: str
    workflow_ref: str


@dataclass(frozen=True)
class Admission:
    runner: str
    repository: str
    sha: str
    reason: str


def loader_contract() -> dict[str, Any]:
    command = (
        "python3 -I -c 'import json; from pathlib import Path; "
        'p=json.loads(Path(".github/workflows/trusted-actors.json").read_text()); '
        'print("actors=" + json.dumps(p["actors"] + [p["queue_actor"]], separators=(",", ":"))); '
        'print("queue_actor=" + json.dumps(p["queue_actor"]))'
        '\' >> "$GITHUB_OUTPUT"'
    )
    return {
        "on": {
            "workflow_call": {
                "outputs": {
                    name: {"value": "${{ jobs.actors.outputs." + name + " }}"} for name in ("actors", "queue_actor")
                }
            }
        },
        "permissions": {"contents": "read"},
        "jobs": {
            "actors": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 2,
                "outputs": {name: "${{ steps.actors.outputs." + name + " }}" for name in ("actors", "queue_actor")},
                "steps": [
                    {
                        "uses": "actions/checkout@v4",
                        "with": {
                            "repository": "the-cloud-clockwork/agentihooks",
                            "ref": "dev",
                            "persist-credentials": False,
                        },
                    },
                    {"name": "Read protected actor approvals", "id": "actors", "run": command},
                ],
            }
        },
    }


def executor_contract() -> dict[str, Any]:
    return {}


def validate_actors(actors: object) -> list[str]:
    if isinstance(actors, dict):
        if set(cast(dict[str, Any], actors)) != {"actors", "queue_actor"} or not isinstance(
            cast(dict[str, Any], actors)["actors"], list
        ):
            raise ValueError("trusted actors policy requires actors and queue_actor")
        approved = validate_actors(cast(dict[str, Any], actors)["actors"])
        queue = cast(dict[str, Any], actors)["queue_actor"]
        if not isinstance(queue, str) or not re.fullmatch(r"[A-Za-z0-9-]+\[bot\]", queue) or queue in approved:
            raise ValueError("trusted actors queue identity must be a distinct platform bot")
        return approved + [queue]
    if (
        not isinstance(actors, list)
        or len(cast(list[Any], actors)) != 3
        or any(
            not isinstance(actor, str) or not re.fullmatch(r"[A-Za-z0-9-]+(?:\[bot\])?", actor)
            for actor in cast(list[Any], actors)
        )
        or len(set(cast(list[Any], actors))) != 3
        or sum(cast(str, actor).endswith("[bot]") for actor in cast(list[Any], actors)) != 2
    ):
        raise ValueError("trusted actors must contain one operator and two distinct app bots")
    return cast(list[str], actors)


def _compact(expression: str) -> str:
    return re.sub(r"'(?:''|[^'])*'|\s+", lambda match: match[0] if match[0].startswith("'") else "", expression)


def _guarded(job: dict[Any, Any], jobs: dict[Any, Any]) -> bool:
    needs = job.get("needs", [])
    needs = [needs] if isinstance(needs, str) else needs
    loader = jobs.get("runner-trust", {})
    if "runner-trust" not in needs or loader != {"uses": LOADER}:
        return False
    expression = str(job.get("if", "")).strip()
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    guard = _compact(GUARD)
    expression = _compact(expression)
    if expression == guard:
        return True
    if not expression.startswith(guard + "&&"):
        return False
    extra = expression[len(guard) + 2 :]
    if not extra or any(token in extra for token in ("||", "?", "}", "{", '"')):
        return False
    depth = 0
    for token in re.findall(r"'(?:''|[^'])*'|.", extra):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _hosted(runner: object) -> bool:
    return isinstance(runner, str) and bool(
        re.fullmatch(r"(?:ubuntu|windows|macos)-(?:latest|[0-9]+(?:\.[0-9]+)*)(?:-arm|-large|-xlarge)?", runner)
    )


def selector(policy: dict[str, Any], pool: str, queue: bool = False, *, trusted_reruns: bool = False) -> str:
    members = json.dumps(policy["actors"], separators=(",", ":"))
    queue_actor = policy["queue_actor"]
    condition = (
        "(github.event_name != 'pull_request_target' && "
        "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
        f"contains(fromJSON('{members}'), github.actor) && contains(fromJSON('{members}'), github.triggering_actor) || "
        "(github.event_name == 'merge_group' || github.event_name == 'push' && github.ref == 'refs/heads/dev') && "
        f"github.actor == '{queue_actor}' && github.triggering_actor == '{queue_actor}')"
    )
    if trusted_reruns:
        condition = condition.replace(
            f"github.triggering_actor == '{queue_actor}'",
            f"(github.triggering_actor == '{queue_actor}' || contains(fromJSON('{members}'), github.triggering_actor))",
        )
    label = f"(github.event_name == 'merge_group' && '{QUEUE_POOLS[pool]}' || '{pool}')" if queue else f"'{pool}'"
    return "${{ " + condition + " && " + label + " || 'ubuntu-latest' }}"


def selectors(policy: object, pool: str) -> set[str]:
    if not isinstance(policy, dict):
        return set()
    return {
        _compact(selector(cast(dict[str, Any], policy), pool, queue, trusted_reruns=reruns))
        for queue in (False, pool in QUEUE_POOLS)
        for reruns in (False, True)
    }


def _selector(runner: object, policy: object) -> bool:
    return isinstance(runner, str) and any(_compact(runner) in selectors(policy, pool) for pool in POOLS)


def _hosted_shared(uses: str) -> bool:
    """Match a hosted only shared workflow, owner and repository without case, path and ref exactly."""
    parts = uses.split("/", 2)
    if len(parts) != 3:
        return False
    return f"{parts[0].lower()}/{parts[1].lower()}/{parts[2]}" in HOSTED_SHARED


def _trusted_runner(job: dict[Any, Any], actors: object) -> bool:
    uses = job.get("uses")
    if isinstance(uses, str) and _hosted_shared(uses):
        return True
    if uses and uses.lower() != SHARED:
        return False
    runner = (job.get("with") or cast(dict[Any, Any], {})).get("runs_on") if uses else job.get("runs-on")
    return _hosted(runner) or _selector(runner, actors)


def check(workflows: dict[str, dict[Any, Any]], actors: object = None) -> list[str]:
    if actors is not None:
        validate_actors(actors)
    problems: list[str] = []
    if "runner-trust.yml" in workflows:
        loader = dict(workflows["runner-trust.yml"])
        loader.pop("name", None)
        if True in loader:
            loader["on"] = loader.pop(True)
        if loader != loader_contract():
            problems.append("runner-trust.yml: runner trust loader may not override protected actor data")
    for file, workflow in workflows.items():
        events = workflow.get("on", workflow.get(True, {}))
        events = [events] if isinstance(events, str) else events
        jobs = workflow.get("jobs", {})
        for name, job in jobs.items():
            uses = job.get("uses", "")
            if uses == LOADER:
                continue
            if uses.startswith("./.github/workflows/"):
                if Path(uses).name not in workflows:
                    problems.append(f"{file}/{name}: runner trust cannot resolve local workflow {uses}")
                continue
            if _trusted_runner(job, actors):
                continue
            if "pull_request_target" in events or not _guarded(job, jobs):
                problems.append(
                    f"{file}/{name}: runner trust requires protected actors, triggering actor, same repository and no target event"
                )
    return problems


def admit(source: Source, pool: str, api: Api) -> Admission:
    return Admission(HOSTED, source.repository, source.sha, "")


def admit_command(environ: Mapping[str, str]) -> int:
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--actors-output", action="store_true")
    args = parser.parse_args(argv)
    policy = json.loads((args.root / ACTORS).read_text())
    actors = validate_actors(policy)
    if args.actors_output:
        print("actors=" + json.dumps(actors, separators=(",", ":")))
        return 0
    import yaml

    workflows = {
        path.name: yaml.safe_load(path.read_text()) or cast(dict[Any, Any], {})
        for path in (args.root / ".github/workflows").iterdir()
        if path.suffix in (".yml", ".yaml")
    }
    problems = check(workflows, policy)
    print(
        f"Runner trust: {len(workflows)} workflows, {sum(len(workflow.get('jobs', {})) for workflow in workflows.values())} jobs, {len(problems)} problems"
    )
    for problem in problems:
        print(f"::error::{problem}")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
