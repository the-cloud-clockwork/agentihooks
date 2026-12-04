"""agentihooks hive create: read antoncore files and land the rendered hive by one pull request, through gh."""

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence

from scripts.hive import auth, machine
from scripts.swarm import queue_admission

Run = Callable[..., subprocess.CompletedProcess[str]]
GH_TIMEOUT_S = 120
RAW = "Accept: application/vnd.github.raw"
AUTO_REFUSED = "auto merge is not allowed"
PASSED = ("SUCCESS", "NEUTRAL", "SKIPPED")
WAITING = (None, "PENDING", "EXPECTED")
OPEN_LIMIT = 1000
TRUNCATED = "truncated"
TREE = f'if .truncated then "{TRUNCATED}" else .tree[].path end'
REQUIRED = '[.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context] | unique'
QUEUED = 'any(.[]; .type == "merge_queue")'
PULL = "query($url: URI!) { resource(url: $url) { ... on PullRequest { id headRefOid baseRefName mergeQueueEntry { id } } } }"
ENQUEUE = (
    "mutation($id: ID!, $head: GitObjectID!) "
    "{ enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head}) { mergeQueueEntry { id } } }"
)


def gh(run: Run, argv: list[str], body: dict | None = None, cwd: str | None = None) -> str:
    stdin = None if body is None else json.dumps(body)
    try:
        done = run(
            ["gh", *argv], input=stdin, capture_output=True, text=True, timeout=GH_TIMEOUT_S, check=False, cwd=cwd
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise auth.HiveError(f"gh {argv[0]} failed ({exc})") from exc
    if done.returncode != 0:
        raise auth.HiveError(f"gh {' '.join(argv[:2])} exited {done.returncode}: {done.stderr.strip()}")
    return done.stdout.rstrip("\n")


def clone(run: Run, repo: str, folder: str) -> str:
    origin = f"https://github.com/{repo}.git"
    for argv in (["git", "init", "-q", folder], ["git", "-C", folder, "remote", "add", "origin", origin]):
        machine.run_checked(run, argv, None, GH_TIMEOUT_S)
    return folder


def read(run: Run, repo: str, path: str, ref: str, cwd: str | None = None) -> str:
    return gh(run, ["api", "-H", RAW, f"repos/{repo}/contents/{path}?ref={ref}"], cwd=cwd) + "\n"


def tree(run: Run, repo: str, ref: str) -> set[str]:
    listed = gh(run, ["api", f"repos/{repo}/git/trees/{ref}?recursive=1", "--jq", TREE])
    if listed == TRUNCATED:
        raise auth.HiveError(f"the {repo} {ref} tree is too large to list, so hive create cannot see its hive files")
    return set(listed.splitlines())


def open_heads(run: Run, repo: str) -> set[str]:
    argv = ["pr", "list", "-R", repo, "--state", "open", "--limit", str(OPEN_LIMIT), "--json", "headRefName"]
    heads = gh(run, [*argv, "--jq", ".[].headRefName"]).splitlines()
    if len(heads) >= OPEN_LIMIT:
        raise auth.HiveError(f"{repo} has {OPEN_LIMIT} or more open pull requests, so hive create cannot see them all")
    return set(heads)


def open_pr(
    run: Run, repo: str, base: str, branch: str, files: Mapping[str, str | None], message: str, cwd: str | None = None
) -> str:
    pending = '[.[] | select(.state != "CLOSED")][0].url // ""'
    found = gh(
        run,
        ["pr", "list", "-R", repo, "--head", branch, "--state", "all", "--json", "url,state", "--jq", pending],
        cwd=cwd,
    )
    if found:
        return found
    head = gh(run, ["api", f"repos/{repo}/git/ref/heads/{base}", "--jq", ".object.sha"], cwd=cwd)
    tree = gh(run, ["api", f"repos/{repo}/git/commits/{head}", "--jq", ".tree.sha"], cwd=cwd)
    entries = [
        {"path": path, "mode": "100644", "type": "blob", **({"sha": None} if text is None else {"content": text})}
        for path, text in files.items()
    ]
    tree = _post(run, f"repos/{repo}/git/trees", {"base_tree": tree, "tree": entries}, cwd)
    commit = _post(run, f"repos/{repo}/git/commits", {"message": message, "tree": tree, "parents": [head]}, cwd)
    _branch(run, repo, branch, commit, cwd)
    title = message.splitlines()[0]
    argv = ["pr", "create", "-R", repo, "--base", base, "--head", branch, "--title", title, "--body", message]
    return gh(run, argv, cwd=cwd)


def _branch(run: Run, repo: str, branch: str, commit: str, cwd: str | None = None) -> None:
    try:
        _post(run, f"repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit}, cwd)
    except auth.HiveError as exc:
        if "Reference already exists" not in str(exc):
            raise
        body = {"sha": commit, "force": True}
        gh(
            run,
            ["api", "-X", "PATCH", f"repos/{repo}/git/refs/heads/{branch}", "--input", "-", "--jq", ".object.sha"],
            body,
            cwd,
        )


def _post(run: Run, path: str, body: dict, cwd: str | None = None) -> str:
    return gh(run, ["api", "-X", "POST", path, "--input", "-", "--jq", ".sha"], body, cwd)


def pr_state(run: Run, url: str) -> str:
    return gh(run, ["pr", "view", url, "--json", "state", "--jq", ".state"])


def merge(run: Run, url: str) -> bool:
    try:
        gh(run, ["pr", "merge", url, "--squash", "--auto"])
    except auth.HiveError as exc:
        if AUTO_REFUSED not in str(exc).lower():
            raise
        return False
    return True


def required_checks(run: Run, repo: str, base: str) -> list[str]:
    return json.loads(gh(run, ["api", f"repos/{repo}/rules/branches/{base}", "--jq", REQUIRED]))


def queued(run: Run, repo: str, base: str) -> bool:
    """Whether the base branch ruleset lands pull requests through a merge queue."""
    return json.loads(gh(run, ["api", f"repos/{repo}/rules/branches/{base}", "--jq", QUEUED])) is True


def enqueue(run: Run, url: str) -> None:
    pull = json.loads(gh(run, ["api", "graphql", "-f", f"query={PULL}", "-f", f"url={url}", "--jq", ".data.resource"]))
    if pull["mergeQueueEntry"]:
        return
    result = queue_admission.enqueue(
        lambda: queue_admission.building(
            lambda query, values: json.loads(
                gh(
                    run,
                    [
                        "api",
                        "graphql",
                        "-f",
                        f"query={query}",
                        *[part for key, value in values.items() for part in ("-f", f"{key}={value}")],
                        "--jq",
                        ".data",
                    ],
                )
            ),
            url,
            pull["baseRefName"],
        ),
        lambda: {
            "queued": gh(
                run,
                [
                    "api",
                    "graphql",
                    "-f",
                    f"query={ENQUEUE}",
                    "-f",
                    f"id={pull['id']}",
                    "-f",
                    f"head={pull['headRefOid']}",
                ],
            )
        },
    )
    if result.get("waiting"):
        raise auth.HiveError(f"waiting to enqueue {url}: {result['waiting']}")


def checks_passed(run: Run, url: str, required: Sequence[str] = (), command: str = "hive create") -> bool:
    rollup = json.loads(gh(run, ["pr", "view", url, "--json", "statusCheckRollup"]))["statusCheckRollup"] or []
    results = [
        (check.get("name") or check.get("context"), check.get("conclusion") or check.get("state")) for check in rollup
    ]
    if required:
        results = [(name, _best([result for found, result in results if found == name])) for name in required]
    failed = [name for name, result in results if result not in (*PASSED, *WAITING)]
    if failed:
        raise auth.HiveError(f"pull request {url} has failed checks: {', '.join(failed)}; fix them and rerun {command}")
    return bool(results) and all(result in PASSED for _, result in results)


def _best(results: list[str | None]) -> str | None:
    for group in (PASSED, WAITING):
        found = [result for result in results if result in group]
        if found:
            return found[0]
    return results[0] if results else None


def squash(run: Run, url: str) -> None:
    gh(run, ["pr", "merge", url, "--squash"])
