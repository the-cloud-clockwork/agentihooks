import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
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
LABELS = {"light": "anton-oss-light", "standard": "anton-oss", "batch": "anton-oss-batch"}
HOSTED = "ubuntu-latest"
EXECUTOR_FILE = "protected-execution.yml"
EXECUTOR = f"the-cloud-clockwork/agentihooks/.github/workflows/{EXECUTOR_FILE}@refs/heads/main"
EXECUTOR_INPUTS = frozenset({"pool", "command", "timeout"})
ADMITTED = "${{ needs.admission.outputs.runner }}"
ORGANIZATION = "the-cloud-clockwork"
REPOSITORIES = frozenset({f"{ORGANIZATION}/agentihooks", f"{ORGANIZATION}/agentibrain-kernel"})
APPS = {"agenticore-app[bot]": 265009420, "tcc-main-ci[bot]": 339839781}
QUEUE_BOT = "github-merge-queue[bot]"
ACTOR_EVENTS = frozenset({"push", "workflow_dispatch", "schedule", "release", "repository_dispatch"})
LOGIN = re.compile(r"[A-Za-z0-9-]+")
SHA = re.compile(r"[0-9a-f]{40}")
QUEUE_REF = re.compile(r"refs/heads/gh-readonly-queue/dev/pr-([0-9]+)-[0-9a-f]{40}")
API = "https://api.github.com/"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
TIMEOUT = 10
CALLS = 24
Api = Callable[[str], tuple[int, Any]]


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
    return {
        "on": {
            "workflow_call": {
                "inputs": {
                    "pool": {"type": "string", "required": True},
                    "command": {"type": "string", "required": True},
                    "timeout": {"type": "number", "default": 30},
                }
            }
        },
        "permissions": {"contents": "read"},
        "jobs": {
            "admission": {
                "runs-on": HOSTED,
                "timeout-minutes": 5,
                "outputs": {
                    name: "${{ steps.admit.outputs." + name + " }}" for name in ("runner", "repository", "commit")
                },
                "steps": [
                    {
                        "name": "Mint the organization membership reader",
                        "id": "token",
                        "uses": "actions/create-github-app-token@v3.2.0",
                        "continue-on-error": True,
                        "with": {
                            "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                            "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
                            "owner": "${{ github.repository_owner }}",
                            "permission-members": "read",
                        },
                    },
                    {
                        "uses": "actions/checkout@v4",
                        "with": {
                            "repository": f"{ORGANIZATION}/agentihooks",
                            "ref": "${{ job.workflow_sha }}",
                            "sparse-checkout": "scripts/ci_runner_trust.py",
                            "sparse-checkout-cone-mode": False,
                            "persist-credentials": False,
                        },
                    },
                    {
                        "name": "Admit only proven organization code",
                        "id": "admit",
                        "env": {
                            "GH_TOKEN": "${{ steps.token.outputs.token }}",
                            "POOL": "${{ inputs.pool }}",
                            "WORKFLOW_REF": "${{ job.workflow_ref }}",
                        },
                        "run": 'python3 -I scripts/ci_runner_trust.py --admit >> "$GITHUB_OUTPUT"',
                    },
                ],
            },
            "execute": {
                "needs": "admission",
                "runs-on": ADMITTED,
                "timeout-minutes": "${{ inputs.timeout }}",
                "steps": [
                    {
                        "uses": "actions/checkout@v4",
                        "with": {
                            "repository": "${{ needs.admission.outputs.repository }}",
                            "ref": "${{ needs.admission.outputs.commit }}",
                            "persist-credentials": False,
                        },
                    },
                    {
                        "name": "Refuse any commit but the admitted one",
                        "env": {"COMMIT": "${{ needs.admission.outputs.commit }}"},
                        "run": 'test "$(git rev-parse HEAD)" = "$COMMIT"',
                    },
                    {
                        "name": "Run the caller command",
                        "env": {"COMMAND": "${{ inputs.command }}"},
                        "run": 'bash -eo pipefail -c "$COMMAND"',
                    },
                ],
            },
        },
    }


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


def _normalized(workflow: dict[Any, Any]) -> dict[Any, Any]:
    found = dict(workflow)
    found.pop("name", None)
    if True in found:
        found["on"] = found.pop(True)
    return found


def _executor_call(uses: str) -> bool:
    return uses.split("@")[0].endswith("/" + EXECUTOR_FILE)


def check(workflows: dict[str, dict[Any, Any]], actors: object = None) -> list[str]:
    if actors is not None:
        validate_actors(actors)
    problems = [
        f"{file}: {message}"
        for file, contract, message in (
            ("runner-trust.yml", loader_contract, "runner trust loader may not override protected actor data"),
            (
                EXECUTOR_FILE,
                executor_contract,
                "protected executor may not change how it admits, allocates or checks out",
            ),
        )
        if file in workflows and _normalized(workflows[file]) != contract()
    ]
    for file, workflow in workflows.items():
        if file == EXECUTOR_FILE:
            continue
        events = workflow.get("on", workflow.get(True, {}))
        events = [events] if isinstance(events, str) else events
        jobs = workflow.get("jobs", {})
        for name, job in jobs.items():
            uses = job.get("uses", "")
            if uses == LOADER:
                continue
            if _executor_call(uses):
                if uses != EXECUTOR or not set(job.get("with") or {}) <= EXECUTOR_INPUTS:
                    problems.append(
                        f"{file}/{name}: runner trust requires the protected executor identity with only its declared inputs"
                    )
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


def github(token: str, budget: int = CALLS) -> Api:
    spent = 0

    def call(path: str) -> tuple[int, Any]:
        nonlocal spent
        if spent == budget:
            raise RuntimeError(f"admission spent its {budget} GitHub API calls")
        spent += 1
        request = urllib.request.Request(API + path, headers={**HEADERS, "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, None

    return call


def trusted(login: str, api: Api) -> bool:
    if login in APPS:
        user = api("users/" + urllib.parse.quote(login))[1]
        return user["type"] == "Bot" and user["id"] == APPS[login]
    return LOGIN.fullmatch(login) is not None and api(f"orgs/{ORGANIZATION}/members/{login}")[0] == 204


def _same_repository(repository: str, pull: Any, api: Api) -> bool:
    return pull["head"]["repo"]["full_name"] == repository and trusted(pull["user"]["login"], api)


def _ahead(repository: str, base: str, sha: str, api: Api) -> list[str]:
    comparison = api(f"repos/{repository}/compare/{base}...{sha}")[1]
    commits: list[str] = [commit["sha"] for commit in comparison["commits"]]
    return commits if comparison["status"] == "ahead" and comparison["total_commits"] == len(commits) else []


def _queued(repository: str, sha: str, api: Api) -> bool:
    commits = _ahead(repository, "dev", sha, api)
    if not commits:
        return False
    refs = api(f"repos/{repository}/git/matching-refs/heads/gh-readonly-queue/dev/")[1]
    pulls = {ref["object"]["sha"]: found[1] for ref in refs if (found := QUEUE_REF.fullmatch(ref["ref"]))}
    return all(
        commit in pulls and _same_repository(repository, api(f"repos/{repository}/pulls/{pulls[commit]}")[1], api)
        for commit in commits
    )


def _merged(repository: str, before: str, sha: str, api: Api) -> bool:
    commits = _ahead(repository, before, sha, api)
    return bool(commits) and all(
        any(
            pull["merge_commit_sha"] == commit and _same_repository(repository, pull, api)
            for pull in api(f"repos/{repository}/commits/{commit}/pulls")[1]
        )
        for commit in commits
    )


def _provenance(name: str, environ: Mapping[str, str], event: dict[str, Any], api: Api) -> bool:
    repository, sha = environ["GITHUB_REPOSITORY"], environ["GITHUB_SHA"]
    actor, trigger = environ["GITHUB_ACTOR"], environ["GITHUB_TRIGGERING_ACTOR"]
    if name == "push" and actor == QUEUE_BOT:
        return (
            environ["GITHUB_REF"] == "refs/heads/dev"
            and (trigger == QUEUE_BOT or trusted(trigger, api))
            and _merged(repository, event["before"], sha, api)
        )
    if not (trusted(actor, api) and trusted(trigger, api)):
        return False
    if name == "pull_request":
        return _same_repository(repository, event["pull_request"], api)
    if name == "merge_group":
        return _queued(repository, sha, api)
    return name in ACTOR_EVENTS


def _label(environ: Mapping[str, str], event: dict[str, Any], api: Api) -> str:
    label = LABELS.get(environ["POOL"], "")
    name = environ["GITHUB_EVENT_NAME"]
    if (
        not label
        or environ["WORKFLOW_REF"] != EXECUTOR
        or environ["GITHUB_REPOSITORY"] not in REPOSITORIES
        or SHA.fullmatch(environ["GITHUB_SHA"]) is None
        or not _provenance(name, environ, event, api)
    ):
        return HOSTED
    return QUEUE_POOLS.get(label, label) if name == "merge_group" else label


def decide(environ: Mapping[str, str], event: dict[str, Any], api: Api) -> str:
    try:
        return _label(environ, event, api)
    except Exception as error:
        print(f"Admission refused: {error!r}", file=sys.stderr)
        return HOSTED


def admit(environ: Mapping[str, str]) -> str:
    event = json.loads(Path(environ["GITHUB_EVENT_PATH"]).read_text())
    runner = decide(environ, event, github(environ["GH_TOKEN"]))
    return f"runner={runner}\nrepository={environ['GITHUB_REPOSITORY']}\ncommit={environ['GITHUB_SHA']}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--actors-output", action="store_true")
    parser.add_argument("--admit", action="store_true")
    args = parser.parse_args(argv)
    if args.admit:
        print(admit(os.environ))
        return 0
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
