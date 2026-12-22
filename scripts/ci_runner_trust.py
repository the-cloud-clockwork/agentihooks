import argparse
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any, cast

ACTORS = ".github/workflows/trusted-actors.json"
LOADER = "the-cloud-clockwork/agentihooks/.github/workflows/runner-trust.yml@dev"
POOLS = ("anton-oss", "anton-oss-light", "anton-oss-batch")
# The only org shared workflow known to place its job on the runner named by its runs_on input.
SHARED = "the-cloud-clockwork/.github/.github/workflows/semgrep-reusable.yml@main"
HOSTED_SHARED = frozenset({"the-cloud-clockwork/agentihooks/.github/workflows/docs-sanity.yml@main"})
QUEUE_POOLS = {"anton-oss": "anton-oss-queue"}
DOCKER_POOLS = {"anton-oss-batch": "anton-oss"}
DOCKER_OUTPUT = "needs.mutation-plan.outputs.docker"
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
EXECUTOR_CALL = f"the-cloud-clockwork/agentihooks/.github/workflows/{EXECUTOR_FILE}@main"
EXECUTOR_INPUTS = frozenset({"pool", "command"})
EXECUTOR_SECRETS = ("TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY")
ADMITTED_RUNNER = "${{ needs.admission.outputs.runner }}"
DEFAULT_GRANT = {"contents": "read", "packages": "read"}
LEVELS = {"read": 1, "write": 2}
ORGANIZATION = "the-cloud-clockwork"
REPOSITORIES = frozenset({f"{ORGANIZATION}/agentihooks", f"{ORGANIZATION}/agentibrain-kernel"})
APPS = {"agenticore-app[bot]": 265009420, "tcc-main-ci[bot]": 339839781}
QUEUE_BOT = "github-merge-queue[bot]"
PROTECTED = ("refs/heads/dev", "refs/heads/main")
CLASS_POOLS = {
    "light": "anton-oss-light",
    "standard": "anton-oss",
    "batch": "anton-oss-batch",
    "queue": "anton-oss-queue",
}
ACTOR_EVENTS = frozenset({"push", "workflow_dispatch", "schedule", "release", "repository_dispatch"})
HOSTED = "ubuntu-latest"
CALL_BUDGET = 32
API_SECONDS = 120
CHAIN_LIMIT = 10
SHA = re.compile(r"[0-9a-f]{40}")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
Api = Callable[[str], tuple[int, Any]]


class Refused(Exception):
    pass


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
    commit: str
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
    admitted = {name: "${{ needs.admission.outputs." + name + " }}" for name in ("repository", "commit")}
    return {
        "on": {
            "workflow_call": {
                "inputs": {
                    "pool": {"type": "string", "required": True},
                    "command": {"type": "string", "required": True},
                },
                "secrets": {name: {"required": False} for name in EXECUTOR_SECRETS},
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
                        "name": "Read the protected admission policy",
                        "uses": "actions/checkout@v4",
                        "with": {
                            "repository": f"{ORGANIZATION}/agentihooks",
                            "ref": "${{ job.workflow_sha }}",
                            "path": "policy",
                            "sparse-checkout": f"/scripts/__init__.py\n/scripts/gh_config.py\n/scripts/ci_runner_trust.py\n/{ACTORS}\n",
                            "sparse-checkout-cone-mode": False,
                            "persist-credentials": False,
                        },
                    },
                    {
                        "name": "Mint the organization App token",
                        "id": "token",
                        "continue-on-error": True,
                        "uses": "actions/create-github-app-token@v3.2.0",
                        "with": {
                            "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                            "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
                            "owner": "${{ github.repository_owner }}",
                            "repositories": "${{ github.event.repository.name }}",
                            "permission-contents": "read",
                            "permission-members": "read",
                            "permission-pull-requests": "read",
                        },
                    },
                    {
                        "name": "Decide admission from event and API provenance",
                        "id": "admit",
                        "working-directory": "policy",
                        "env": {
                            "GH_TOKEN": "${{ steps.token.outputs.token }}",
                            "JOB_WORKFLOW_REF": "${{ job.workflow_ref }}",
                            "POOL": "${{ inputs.pool }}",
                        },
                        "run": "python3 -m scripts.ci_runner_trust --admit",
                    },
                ],
            },
            "execute": {
                "needs": "admission",
                "runs-on": ADMITTED_RUNNER,
                "timeout-minutes": 60,
                "steps": [
                    {
                        "name": "Check out the admitted commit",
                        "uses": "actions/checkout@v4",
                        "with": {
                            "repository": admitted["repository"],
                            "ref": admitted["commit"],
                            "persist-credentials": False,
                        },
                    },
                    {
                        "name": "Refuse any commit but the admitted one",
                        "env": {"ADMITTED": admitted["commit"]},
                        "run": 'test "$(git rev-parse HEAD)" = "$ADMITTED"',
                    },
                    {
                        "name": "Run the admitted command",
                        "env": {"COMMAND": "${{ inputs.command }}"},
                        "run": 'bash --noprofile --norc -eo pipefail -c "$COMMAND"',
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


def selector(
    policy: dict[str, Any], pool: str, queue: bool = False, *, trusted_reruns: bool = False, docker: bool = False
) -> str:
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
    if docker:
        label = f"({DOCKER_OUTPUT} == 'true' && '{DOCKER_POOLS[pool]}' || '{pool}')"
    return "${{ " + condition + " && " + label + " || 'ubuntu-latest' }}"


def selectors(policy: object, pool: str) -> set[str]:
    if not isinstance(policy, dict):
        return set()
    return {
        _compact(selector(cast(dict[str, Any], policy), pool, queue, trusted_reruns=reruns, docker=docker))
        for queue in (False, pool in QUEUE_POOLS)
        for reruns in (False, True)
        for docker in (False, pool in DOCKER_POOLS and not queue)
    }


def _selector(runner: object, policy: object) -> bool:
    return isinstance(runner, str) and any(_compact(runner) in selectors(policy, pool) for pool in POOLS)


def _remote(uses: str) -> str:
    """Return a remote workflow reference with owner and repository lowered and path and ref exact, or ''."""
    parts = uses.split("/", 2)
    if len(parts) != 3:
        return ""
    return f"{parts[0].lower()}/{parts[1].lower()}/{parts[2]}"


def _hosted_shared(uses: str) -> bool:
    """Match a hosted only shared workflow, owner and repository without case, path and ref exactly."""
    return _remote(uses) in HOSTED_SHARED


def _trusted_runner(job: dict[Any, Any], actors: object) -> bool:
    uses = job.get("uses")
    if isinstance(uses, str) and _hosted_shared(uses):
        return True
    if uses:
        return _remote(uses) == SHARED and _hosted((job.get("with") or cast(dict[Any, Any], {})).get("runs_on"))
    runner = job.get("runs-on")
    return _hosted(runner) or _selector(runner, actors)


def _calls_executor(uses: str) -> bool:
    return uses.partition("@")[0].lower().endswith(f"/.github/workflows/{EXECUTOR_FILE}")


def _ruled_call(uses: str) -> bool:
    """Return whether a call's secrets already have a rule: the executor names its own, docs sanity runs hosted only."""
    return _calls_executor(uses) or _hosted_shared(uses)


def executor_call(job: dict[Any, Any]) -> bool:
    from scripts.ci_executor import RECIPE_NAMES, recipe

    called = job.get("with")
    if job.get("uses") != EXECUTOR_CALL or not isinstance(called, dict):
        return False
    inputs = cast(dict[Any, Any], called)
    selected = inputs.get("recipe", "command")
    if not (
        frozenset(inputs) in (EXECUTOR_INPUTS, EXECUTOR_INPUTS | {"recipe"})
        and isinstance(inputs["command"], str)
        and isinstance(selected, str)
        and selected in RECIPE_NAMES
        and inputs["pool"] in tuple(CLASS_POOLS)
    ):
        return False
    names = (*EXECUTOR_SECRETS, *sorted(recipe(selected).authority.secrets))
    return job.get("secrets") == {name: "${{ secrets." + name + " }}" for name in names}


def covers(granted: object, needed: Mapping[str, str]) -> bool:
    if granted is None:
        granted = DEFAULT_GRANT
    if granted in ("read-all", "write-all"):
        granted = {scope: str(granted).removesuffix("-all") for scope in needed}
    if not isinstance(granted, dict):
        return False
    scopes = cast(dict[Any, Any], granted)
    return all(LEVELS.get(str(scopes.get(scope)), 0) >= LEVELS[level] for scope, level in needed.items())


def _call_problems(key: str, job: dict[Any, Any], inherited: object, recipes: bool) -> list[str]:
    from scripts.ci_executor import recipe
    from scripts.ci_executor.authority import CALLER, PROFILES, profile_of

    if not executor_call(job):
        return [f"{key}: protected execution is called only at {EXECUTOR_CALL} with a class pool and the App secrets"]
    called: dict[Any, Any] = job["with"]
    if "recipe" in called and not recipes:
        return [f"{key}: protected execution takes a recipe only once the installed executor declares one"]
    held = recipe(called.get("recipe", "command")).authority
    granted = job.get("permissions", inherited)
    needed = held.permissions or PROFILES["read"]
    if covers(granted, needed):
        if held.profile != CALLER or profile_of(granted):
            return []
        return [f"{key}: protected execution hands a carried job its caller's grant, which must be a protected profile"]
    grant = ", ".join(f"{scope} {level}" for scope, level in sorted(needed.items()))
    return [f"{key}: protected execution needs the caller to grant {grant}"]


def _executor_job(file: str, job: dict[Any, Any]) -> bool:
    return _calls_executor(job.get("uses", "")) or file == EXECUTOR_FILE and job.get("runs-on") == ADMITTED_RUNNER


def _undeclared_reads(file: str, workflow: dict[Any, Any], declared: Collection[str]) -> list[str]:
    jobs = cast(dict[str, dict[Any, Any]], workflow.get("jobs") or {})
    callers = [name for name, job in jobs.items() if _calls_executor(job.get("uses", ""))]
    problems: list[str] = []
    for name, job in jobs.items():
        needs: Any = job.get("needs") or []
        text = json.dumps(job, default=str)
        for caller in [caller for caller in callers if caller in ([needs] if isinstance(needs, str) else needs)]:
            quoted = re.escape(caller)
            pattern = (
                rf"needs(?:\.{quoted}|\[\s*'{quoted}'\s*\])\.outputs(?:\.([A-Za-z_][A-Za-z0-9_-]*)|\[\s*'([^']*)'\s*\])"
            )
            problems += [
                f"{file}/{name}: reads output {read} of {caller}, which the protected executor does not declare"
                for read in ("".join(found) for found in re.findall(pattern, text))
                if read not in declared
            ]
    return problems


def _executor_problems(workflows: dict[str, dict[Any, Any]]) -> list[str]:
    from scripts.ci_executor import candidate_contract, is_candidate

    problems: list[str] = []
    installed = executor_contract()
    if EXECUTOR_FILE in workflows:
        executor = dict(workflows[EXECUTOR_FILE])
        executor.pop("name", None)
        if True in executor:
            executor["on"] = executor.pop(True)
        if is_candidate(executor):
            installed = candidate_contract()
        elif executor != installed:
            problems.append(
                f"{EXECUTOR_FILE}: protected execution may only run the admitted runner on the admitted commit"
            )
    called = installed["on"]["workflow_call"]
    for file, workflow in workflows.items():
        problems += _undeclared_reads(file, workflow, called.get("outputs", {}))
    return problems + [
        problem
        for file, workflow in workflows.items()
        for name, job in workflow.get("jobs", {}).items()
        if _calls_executor(job.get("uses", ""))
        for problem in _call_problems(f"{file}/{name}", job, workflow.get("permissions"), "recipe" in called["inputs"])
    ]


def _events(workflow: dict[Any, Any]) -> Any:
    events = workflow.get("on", workflow.get(True, {}))
    return [events] if isinstance(events, str) else events or {}


def _targeted(workflows: dict[str, dict[Any, Any]]) -> set[str]:
    pending = [file for file, workflow in workflows.items() if "pull_request_target" in _events(workflow)]
    targeted = set(pending)
    while pending:
        for job in workflows[pending.pop()].get("jobs", {}).values():
            uses = job.get("uses", "")
            called = Path(uses).name
            if uses.startswith("./.github/workflows/") and called in workflows and called not in targeted:
                targeted.add(called)
                pending.append(called)
    return targeted


def check(workflows: dict[str, dict[Any, Any]], actors: object = None) -> list[str]:
    from scripts.ci_tests_file import inherit_problems

    if actors is not None:
        validate_actors(actors)
    problems = inherit_problems(
        {
            file: {"jobs": {name: job for name, job in jobs.items() if not _ruled_call(job.get("uses", ""))}}
            for file, jobs in ((file, workflow.get("jobs", {})) for file, workflow in workflows.items())
        }
    )
    if "runner-trust.yml" in workflows:
        loader = dict(workflows["runner-trust.yml"])
        loader.pop("name", None)
        if True in loader:
            loader["on"] = loader.pop(True)
        if loader != loader_contract():
            problems.append("runner-trust.yml: runner trust loader may not override protected actor data")
    problems.extend(_executor_problems(workflows))
    targeted = _targeted(workflows)
    for file, workflow in workflows.items():
        jobs = workflow.get("jobs", {})
        for name, job in jobs.items():
            uses = job.get("uses", "")
            if uses == LOADER or (_executor_job(file, job) and file not in targeted):
                continue
            if uses.startswith("./.github/workflows/"):
                if Path(uses).name not in workflows:
                    problems.append(f"{file}/{name}: runner trust cannot resolve local workflow {uses}")
                continue
            if _trusted_runner(job, actors):
                continue
            if file in targeted or uses or not _guarded(job, jobs):
                problems.append(
                    f"{file}/{name}: runner trust requires protected actors, triggering actor, same repository and no target event"
                )
    return problems


def _read(api: Api, path: str) -> Any:
    status, body = api(path)
    if status != 200:
        raise ValueError(f"GET {path} answered {status}")
    return body


def _budgeted(api: Api) -> Api:
    left = [CALL_BUDGET]
    deadline = monotonic() + API_SECONDS

    def call(path: str) -> tuple[int, Any]:
        if left[0] <= 0:
            raise ValueError("the API call budget is spent")
        if monotonic() > deadline:
            raise ValueError("the API deadline has passed")
        left[0] -= 1
        return api(path)

    return call


def _trusted(login: str, api: Api, actors: Collection[str]) -> bool:
    if login in APPS:
        if login not in actors:
            return False
        status, user = api(f"users/{urllib.parse.quote(login)}")
        return status == 200 and user["id"] == APPS[login] and user["type"] == "Bot"
    return bool(LOGIN.fullmatch(login)) and api(f"orgs/{ORGANIZATION}/members/{login}")[0] == 204


def _author(pull: Any, repository: str) -> str:
    if pull["head"]["repo"]["full_name"] != repository:
        raise Refused(f"pull request {pull['number']} comes from outside {repository}")
    return str(pull["user"]["login"])


def _commits_ahead(repository: str, base: str, head: str, api: Api) -> list[tuple[str, str]]:
    if not SHA.fullmatch(base):
        raise Refused(f"{base!r} is not a full base commit")
    compare = _read(api, f"repos/{repository}/compare/{base}...{head}")
    commits = [
        (str(commit["sha"]), [str(parent["sha"]) for parent in commit["parents"]]) for commit in compare["commits"]
    ]
    parents = [base, *(sha for sha, _ in commits)]
    if (
        compare["status"] != "ahead"
        or not 0 < len(commits) <= CHAIN_LIMIT
        or compare["total_commits"] != len(commits)
        or commits[-1][0] != head
        or any(found != [parents[index]] for index, (_, found) in enumerate(commits))
    ):
        raise Refused(f"{base}...{head} is not a linear chain of at most {CHAIN_LIMIT} commits")
    return [(sha, parents[index]) for index, (sha, _) in enumerate(commits)]


def _merged_pull(repository: str, sha: str, api: Api) -> Any:
    for pull in _read(api, f"repos/{repository}/commits/{sha}/pulls?per_page=100"):
        if pull["merge_commit_sha"] == sha and pull["merged_at"]:
            return pull
    raise Refused(f"commit {sha} traces to no queued or merged pull request")


def _merge_group_authors(source: Source, api: Api) -> set[str]:
    group = source.payload["merge_group"]
    if group["head_sha"] != source.sha or group["base_ref"] not in PROTECTED:
        raise Refused("the merge group is not the admitted commit on a protected branch")
    branch = str(group["base_ref"]).removeprefix("refs/heads/")
    entry = re.compile(f"refs/heads/gh-readonly-queue/{branch}/pr-([0-9]+)-([0-9a-f]{{40}})")
    queued = {
        str(ref["object"]["sha"]): match.groups()
        for ref in _read(api, f"repos/{source.repository}/git/matching-refs/heads/gh-readonly-queue/{branch}/")
        if (match := entry.fullmatch(str(ref["ref"])))
    }
    authors: set[str] = set()
    for sha, parent in _commits_ahead(source.repository, str(group["base_sha"]), source.sha, api):
        found = queued.get(sha)
        if found and found[1] == parent:
            pull = _read(api, f"repos/{source.repository}/pulls/{found[0]}")
        else:
            pull = _merged_pull(source.repository, sha, api)
        authors.add(_author(pull, source.repository))
    return authors


def _queue_push_authors(source: Source, api: Api) -> set[str]:
    if source.ref not in PROTECTED or source.payload["after"] != source.sha:
        raise Refused("the merge queue push is not the admitted commit on a protected branch")
    return {
        _author(_merged_pull(source.repository, sha, api), source.repository)
        for sha, _ in _commits_ahead(source.repository, str(source.payload["before"]), source.sha, api)
    }


def _identities(source: Source, api: Api) -> set[str]:
    people = {source.actor, source.triggering_actor}
    if "" in people:
        raise Refused("the run names no actor or triggering actor")
    if source.event == "pull_request":
        return people | {_author(source.payload["pull_request"], source.repository)}
    if source.event == "merge_group":
        return people - {QUEUE_BOT} | _merge_group_authors(source, api)
    if source.event == "push" and QUEUE_BOT in people:
        return people - {QUEUE_BOT} | _queue_push_authors(source, api)
    if source.event in ACTOR_EVENTS:
        return people
    raise Refused(f"the {source.event or 'unnamed'} event never reaches a home lab runner")


def _refusal(source: Source, pool: str, api: Api, actors: Collection[str]) -> str | None:
    if source.workflow_ref != EXECUTOR:
        return f"the executor runs as {source.workflow_ref or 'an unnamed workflow'}, not {EXECUTOR}"
    if source.repository not in REPOSITORIES:
        return f"{source.repository or 'an unnamed repository'} is not a protected repository"
    if pool not in CLASS_POOLS:
        return f"pool {pool!r} is not light, standard, batch or queue"
    if pool == "queue" and source.event != "merge_group":
        return "the queue pool requires merge group provenance"
    if not SHA.fullmatch(source.sha):
        return "the run names no full commit"
    try:
        for login in sorted(_identities(source, api)):
            if not _trusted(login, api, actors):
                return f"{login} is not an organization member or a verified organization App"
    except Refused as refused:
        return str(refused)
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as error:
        return f"provenance could not be proven: {error!r}"
    return None


def admit(source: Source, pool: str, api: Api, actors: Collection[str]) -> Admission:
    refusal = _refusal(source, pool, _budgeted(api), actors)
    if refusal:
        return Admission(HOSTED, source.repository, source.sha, refusal)
    runner = CLASS_POOLS[pool]
    if source.event == "merge_group":
        runner = QUEUE_POOLS.get(runner, runner)
    return Admission(runner, source.repository, source.sha, "admitted")


def _github(token: str) -> Api:
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)

    def call(path: str) -> tuple[int, Any]:
        if not token:
            raise PermissionError("the admission holds no App token")
        request = urllib.request.Request(
            f"https://api.github.com/{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with opener.open(request, timeout=10) as response:
                body = response.read()
                return response.status, json.loads(body) if body else None
        except urllib.error.HTTPError as error:
            return error.code, None

    return call


def _event(path: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return cast(dict[str, Any], payload) if isinstance(payload, dict) else None


def _actors(root: Path) -> list[str] | None:
    try:
        return validate_actors(json.loads((root / ACTORS).read_text()))
    except (OSError, ValueError):
        return None


def admit_command(environ: Mapping[str, str], root: Path) -> int:
    payload = _event(environ.get("GITHUB_EVENT_PATH", ""))
    actors = _actors(root)
    source = Source(
        event=environ.get("GITHUB_EVENT_NAME", ""),
        payload=payload or {},
        repository=environ.get("GITHUB_REPOSITORY", ""),
        sha=environ.get("GITHUB_SHA", ""),
        ref=environ.get("GITHUB_REF", ""),
        actor=environ.get("GITHUB_ACTOR", ""),
        triggering_actor=environ.get("GITHUB_TRIGGERING_ACTOR", ""),
        workflow_ref=environ.get("JOB_WORKFLOW_REF", ""),
    )
    if payload is None:
        decision = Admission(HOSTED, source.repository, source.sha, "the event file could not be read")
    elif actors is None:
        decision = Admission(HOSTED, source.repository, source.sha, "the protected actor list could not be read")
    else:
        decision = admit(source, environ.get("POOL", ""), _github(environ.get("GH_TOKEN", "")), actors)
    with Path(environ["GITHUB_OUTPUT"]).open("a") as outputs:
        outputs.write(f"runner={decision.runner}\nrepository={decision.repository}\ncommit={decision.commit}\n")
    print(f"Admission: {decision.runner} for {decision.repository} at {decision.commit}: {decision.reason}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--actors-output", action="store_true")
    parser.add_argument("--admit", action="store_true")
    args = parser.parse_args(argv)
    if args.admit:
        return admit_command(os.environ, args.root)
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
    from scripts import ci_tests_file

    problems = ci_tests_file.problems(workflows) + check(ci_tests_file.view(workflows, policy), policy)
    print(
        f"Runner trust: {len(workflows)} workflows, {sum(len(workflow.get('jobs', {})) for workflow in workflows.values())} jobs, {len(problems)} problems"
    )
    for problem in problems:
        print(f"::error::{problem}")
    return int(bool(problems))


if __name__ == "__main__":
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
