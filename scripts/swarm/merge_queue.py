import json
import os
import subprocess
import time
from collections.abc import Callable, Collection
from dataclasses import replace
from math import ceil
from pathlib import Path
from typing import Any

from scripts.swarm import (
    delivery_batching,
    github_reads,
    landing_stop,
    ledger_client,
    ledger_events,
    queue_admission,
    run_wait,
    staged_compatibility,
)
from scripts.swarm.store import SwarmError
from scripts.tick.adapters.github import GitHubSourceControl
from scripts.tick.deadline import Deadline, nearest

FRESHNESS = """query($url: URI!) { resource(url: $url) { ... on PullRequest {
    repository { nameWithOwner }
    baseRefName baseRef { branchProtectionRule { requiredStatusCheckContexts requiredStatusChecks { context app { databaseId } } } }
} } }"""
FIELDS = 'id state headRefOid baseRefName mergeQueueEntry { id position state } isDraft mergeable mergeStateStatus reviewDecision repository { nameWithOwner mergeQueue(branch: "dev") { id } } changedFiles body'
STATE = "query($url: URI!) { resource(url: $url) { ... on PullRequest { " + FIELDS + " } } }"
QUEUE = """mutation($id: ID!, $head: GitObjectID!) {
    enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head}) { mergeQueueEntry { id } }
}"""

DEQUEUE = """mutation($id: ID!) {
    dequeuePullRequest(input: {id: $id}) { mergeQueueEntry { id } }
}"""


MERGE = """mutation($id: ID!, $head: GitObjectID!) {
  mergePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head, mergeMethod: SQUASH}) {
    pullRequest { state mergeCommit { oid } }
  }
}"""
POLL = 15
TIMEOUT = 20
ATTEMPTS = 40
COMPARE_FILE_LIMIT = 300
MERGEABLE = ("CLEAN", "HAS_HOOKS", "UNSTABLE")
OWN_GATE = "the repository's own gate"
WORKFLOWS = """query($url: URI!) { resource(url: $url) { ... on PullRequest { commits(last: 1) { nodes { commit {
    file(path: ".github/workflows") { object { ... on Tree { entries { name object { ... on Blob { text } } } } } }
} } } } } }"""


READER = GitHubSourceControl("", Path(), "dev")


def _port(run: Callable[..., Any]) -> GitHubSourceControl:
    """The GitHub adapter calling one gh runner with text output, a whole second timeout and the caller's signed
    environment when it sets one."""

    def gh(argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        """Run one adapter gh call through the caller's runner and return its completed process."""
        signed = {"env": options["env"]} if "env" in options else {}
        done = run(argv, capture_output=True, text=True, timeout=ceil(options["timeout"]), **signed)
        return subprocess.CompletedProcess(argv, done.returncode, done.stdout, done.stderr)

    return replace(READER, gh=gh)


def _failure(exc: subprocess.CalledProcessError) -> str:
    """The trimmed error text of a failed gh call, as text."""
    stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else exc.stderr or ""
    return stderr.strip()


def graphql(
    query: str, variables: dict[str, str], run: Callable[..., Any] = subprocess.run, timeout: float = TIMEOUT
) -> dict[str, Any]:
    try:
        with github_reads.calling(github_reads.CALLER.get()):
            response = _port(run).graph(query, variables, deadline=Deadline.after(timeout))
        if response.get("errors"):
            raise SwarmError("; ".join(error["message"] for error in response["errors"]))
        data = response["data"]
        if not isinstance(data, dict):
            raise SwarmError("GitHub API returned no data")
        return data
    except subprocess.CalledProcessError as exc:
        raise SwarmError(_failure(exc) or "GitHub API failed") from exc
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise SwarmError(f"GitHub API: {exc}") from exc


def rest(path: str, run: Callable[..., Any]) -> Any:
    """Read one REST resource through the adapter's download tool, charged to the reader in force."""
    if run_wait.backing_off():
        raise SwarmError(f"GitHub API rate limit backoff holds {path}")
    try:
        with github_reads.calling(github_reads.CALLER.get()):
            return json.loads(_port(run).download(path, deadline=nearest(Deadline.after(TIMEOUT))))
    except subprocess.CalledProcessError as exc:
        if run_wait.rate_limited(_failure(exc)):
            run_wait.hold(path)
        raise SwarmError(_failure(exc) or "GitHub API failed") from exc
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise SwarmError(f"GitHub API: {exc}") from exc


def required_names(url: str, run: Callable[..., Any]) -> dict[str, Any]:
    """The checks the rules and the protection of the base branch require, each with the app it must come from."""
    resource = graphql(FRESHNESS, {"url": url}, run)["resource"]
    repo = resource["repository"]["nameWithOwner"]
    path = f"repos/{repo}/rules/branches/{resource['baseRefName']}"
    with github_reads.calling("swarm.checks.rules"):
        rules = github_reads.snapshot(path, time.time(), lambda: {"rules": rest(path, run)})["rules"]
    protection = (resource.get("baseRef") or {}).get("branchProtectionRule") or {}
    expected = dict.fromkeys(protection.get("requiredStatusCheckContexts") or [])
    expected.update(
        (check["context"], (check.get("app") or {}).get("databaseId"))
        for check in protection.get("requiredStatusChecks") or []
    )
    expected.update(
        (check["context"], check.get("integration_id"))
        for rule in rules
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    )
    return expected


def graded_view(url: str, run: Callable[..., Any], names: dict[str, Any]) -> "ledger_events.PullRequest | None":
    """The pull request graded on the required ``names``, or on its declared gate when there are none."""

    def read(command: list[str], **kwargs: Any) -> Any:
        try:
            done = run(command, **kwargs)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SwarmError(f"GitHub API: {exc}") from exc
        if done.returncode:
            raise SwarmError(done.stderr.strip() or "GitHub API failed")
        return done

    return ledger_events.view(url, _port(read), required_checks=names)


def required_view(url: str, run: Callable[..., Any]) -> "ledger_events.PullRequest | None":
    return graded_view(url, run, required_names(url, run))


def gate_hold(why: str) -> SwarmError:
    """The refusal of a merge whose repository declares its own gate, saying ``why`` that gate is not green."""
    return SwarmError(
        f"{OWN_GATE} {ledger_events.GATE} must be green on the current pull request head before merging; {why}"
    )


def hold_on_gate(pull: "ledger_events.PullRequest | None", head: str) -> None:
    """Raise the gate's refusal when ``pull`` was graded on its declared gate at ``head``."""
    if pull is None or not pull.declared_gate or pull.head != head:
        return
    if pull.failed:
        raise gate_hold(f"failed: {', '.join(pull.failed)}")
    raise gate_hold("it is still running or has not reported" if pull.running else "it ended without passing")


def declares_gate(url: str, run: Callable[..., Any]) -> bool:
    """Whether a workflow file at the head of the pull request declares the repository's own gate."""
    nodes = graphql(WORKFLOWS, {"url": url}, run)["resource"]["commits"]["nodes"]
    return any(ledger_events.declares_gate(node["commit"].get("file")) for node in nodes)


def refuse(pull: "ledger_events.PullRequest | None", head: str) -> None:
    hold_on_gate(pull, head)
    failed = f"; failed: {', '.join(pull.failed)}" if pull and pull.failed else ""
    raise SwarmError(f"required checks on the current pull request head must pass before queueing{failed}")


def gated_view(url: str, run: Callable[..., Any]) -> "ledger_events.PullRequest | None":
    """The required view, which holds the merge when the checks cannot be read, no check is known to be required and
    the repository declares its own gate."""
    names: dict[str, Any] = {}
    pull = unread = None
    try:
        names = required_names(url, run)
        pull = graded_view(url, run, names)
    except SwarmError as exc:
        if "not accessible by integration" not in str(exc):
            raise
        unread = exc
    if pull is None and not names and declares_gate(url, run):
        raise gate_hold("its checks could not be read")
    if unread is not None:
        raise unread
    return pull


def require_green(url: str, head: str, run: Callable[..., Any]) -> None:
    pull = gated_view(url, run)
    if pull is None or pull.head != head or not pull.resolved or pull.red:
        refuse(pull, head)


def readable_view(url: str, run: Callable[..., Any]) -> "ledger_events.PullRequest | None":
    try:
        return gated_view(url, run)
    except SwarmError as exc:
        if "not accessible by integration" not in str(exc):
            raise
        return None


def settle(url: str, head: str, run: Callable[..., Any], attempts: int) -> None:
    status, pull = "PENDING", None
    for attempt in range(attempts):
        if attempt:
            time.sleep(POLL)
        pull = readable_view(url, run)
        if pull is not None:
            if pull.head != head or pull.red:
                refuse(pull, head)
            if pull.resolved:
                return
            continue
        raw = graphql(STATE, {"url": url}, run)["resource"]
        if raw["headRefOid"] != head:
            raise SwarmError("the pull request head moved; merge the new head once its checks pass")
        status = raw["mergeStateStatus"]
        if status in MERGEABLE:
            return
        if status == "DIRTY":
            raise SwarmError("the pull request conflicts with dev; merge dev into it before merging")
    hold_on_gate(pull, head)
    raise SwarmError(f"required checks on the current pull request head must pass before merging; merge state {status}")


def squash(raw: dict, run) -> str | None:
    try:
        merged = graphql(MERGE, {"id": raw["id"], "head": raw["headRefOid"]}, run)
    except SwarmError as exc:
        if "not accessible by integration" not in str(exc):
            raise
        raise SwarmError(
            f"squash merge refused: {exc}; the GitHub App token needs the pull requests write permission"
        ) from exc
    return ((merged["mergePullRequest"]["pullRequest"] or {}).get("mergeCommit") or {}).get("oid")


def journaled(journal, action: str, url: str, head: str, call: Callable[[], dict]) -> dict:
    if journal is None:
        return call()
    before = journal.groups()
    errors = []
    try:
        return call()
    except SwarmError as exc:
        errors.append(str(exc))
        raise
    finally:
        journal.write(action, url, head, before, journal.groups(), errors)


def _prioritized(priority: Callable[[], Any]) -> dict[str, Any]:
    """The outcome of the optional priority step run after an accepted enqueue, or its error text under
    ``priority_error``, so the accepted queue outcome still reaches the caller."""
    try:
        return {"priority": priority()}
    except Exception as exc:
        return {"priority_error": str(exc)}


def batching_admission(url: str, raw: dict[str, Any], journal: Any, run: Callable[..., Any]) -> dict[str, Any]:
    """The size evidence that admits the observed head, recorded on the journal: an exemption the journal context
    carries or a head the journal already admitted skips the check."""
    exempt = (getattr(journal, "context", None) or {}).get("exempt")
    if not exempt and journal is not None and journal.admitted(raw["headRefOid"]):
        exempt = "admitted"
    if exempt:
        evidence = {"head": raw["headRefOid"], "files": raw.get("changedFiles"), "exempt": exempt}
    else:
        evidence = size_admission(url, raw, journal, run)
    if journal is not None:
        journal.context["batching"] = evidence
    return evidence


def current_files(raw: dict[str, Any], run: Callable[..., Any]) -> int:
    """The files the head changes against the current tip of its base branch. A comparison lists at most
    ``COMPARE_FILE_LIMIT`` files, so a full list never lowers the count GitHub reported."""
    path = f"repos/{raw['repository']['nameWithOwner']}/compare/{raw['baseRefName']}...{raw['headRefOid']}"
    compared = rest(path, run)
    files = compared.get("files") if isinstance(compared, dict) else None
    if not isinstance(files, list) or not files:
        raise SwarmError("delivery size against current dev is unverified; GitHub listed no files for the comparison")
    return len(files) if len(files) < COMPARE_FILE_LIMIT else max(len(files), raw["changedFiles"])


def size_admission(url: str, raw: dict[str, Any], journal: Any, run: Callable[..., Any]) -> dict[str, Any]:
    slug = (getattr(journal, "context", None) or {}).get("swarm") or os.environ.get("AGENTIHOOKS_SWARM")
    subjects: list[dict[str, Any]] = []
    members: list[dict[str, Any]] = []
    if slug:
        ledger = ledger_client.LedgerClient()
        try:
            subjects = ledger.tasks_targeting(slug, url)
            if not subjects:
                raise SwarmError("no task of the swarm owns this pull request")
            if any(row.get("batching_oversize") for row in subjects):
                members = ledger.members(slug)
        except (ledger_client.LedgerUnreachable, ledger_client.LedgerRefused, ledger_client.LedgerGone) as exc:
            raise SwarmError(f"the tasks owning this pull request are unreadable: {exc}") from exc
    masters = {member["id"] for member in members if member.get("role") == "orchestrator"}
    return delivery_batching.admission(raw, subjects, masters, lambda: current_files(raw, run))


def operate(
    action: str,
    url: str,
    run: Callable[..., Any] = subprocess.run,
    admit: Callable[[str], Any] | None = None,
    journal: Any = None,
    attempts: int = 1,
    priority: Callable[[], Any] | None = None,
) -> dict:
    raw = graphql(STATE, {"url": url}, run)["resource"]
    if not raw:
        raise SwarmError("GitHub URL does not identify a pull request")
    if action != "state" and raw["baseRefName"] != "dev":
        raise SwarmError("swarm merge queue operations require a pull request into dev")
    merged: dict[str, Any] = {}
    evidence: dict[str, Any] = {}
    if action == "queue" and raw["mergeQueueEntry"] is None:
        landing_stop.require(url, (getattr(journal, "context", None) or {}).get("task", ""))
        staged_compatibility.require(url, raw["headRefOid"], raw.get("body") or "", run)
        if admit is not None:
            admit(raw["headRefOid"])
        if raw["repository"]["mergeQueue"] is None:
            if raw["isDraft"] or raw["reviewDecision"] not in (None, "APPROVED"):
                raise SwarmError("squash merge requires a ready pull request with green checks and no pending review")
            settle(url, raw["headRefOid"], run, attempts)
            evidence = batching_admission(url, raw, journal, run)
            merged = {"merge_commit": squash(raw, run)}
        else:
            require_green(url, raw["headRefOid"], run)
            variables = {"id": raw["id"], "head": raw["headRefOid"]}

            def enqueue() -> dict[str, Any]:
                evidence.update(batching_admission(url, raw, journal, run))
                return journaled(journal, "queue", url, raw["headRefOid"], lambda: graphql(QUEUE, variables, run))

            queued = queue_admission.enqueue(lambda: building(url, run), enqueue)
            merged = queued if queued.get("waiting") else {}
            if priority is not None and not merged:
                merged = _prioritized(priority)
        raw = graphql(STATE, {"url": url}, run)["resource"]
    if action == "dequeue":
        journaled(journal, "dequeue", url, raw["headRefOid"], lambda: graphql(DEQUEUE, {"id": raw["id"]}, run))
        raw = graphql(STATE, {"url": url}, run)["resource"]
    return {
        "url": url,
        "state": raw["state"],
        "head": raw["headRefOid"],
        "queued": raw["mergeQueueEntry"] is not None,
        "entry": raw["mergeQueueEntry"],
        **({"batching": evidence} if "oversize" in evidence else {}),
        **merged,
    }


def waiting_around(url: str, target: str, run: Callable[..., Any], lift: bool) -> tuple[list[dict], list[dict]]:
    query = """query($url: URI!, $after: String) { resource(url: $url) { ... on PullRequest {
      repository { mergeQueue(branch: "dev") { entries(first: 100, after: $after) {
        nodes { state pullRequest { id url headRefOid } }
        pageInfo { hasNextPage endCursor }
      } } }
    } } }"""
    variables = {"url": url}
    ahead, behind = [], []
    waiting = ahead
    while True:
        page = graphql(query, variables, run)["resource"]["repository"]["mergeQueue"]["entries"]
        for entry in page["nodes"]:
            if entry["pullRequest"]["id"] == target:
                waiting = behind
            elif lift or entry["state"] == "QUEUED":
                waiting.append(entry["pullRequest"])
        if not page["pageInfo"]["hasNextPage"]:
            return ahead, behind
        variables["after"] = page["pageInfo"]["endCursor"]


ENTRIES = queue_admission.ENTRIES
BUILDING = queue_admission.BUILDING


def building(url: str, run: Callable[..., Any] = subprocess.run) -> int | None:
    """The dev merge queue entries that build or wait to build, read through the repository of ``url``; None when
    GitHub does not answer the read."""
    try:
        queue = graphql(ENTRIES, {"url": url}, run)["resource"]["repository"]["mergeQueue"]
        return 0 if queue is None else sum(entry["state"] in BUILDING for entry in queue["entries"]["nodes"])
    except (SwarmError, KeyError, TypeError):
        return None


class Untracked:
    def add(self, pull: dict) -> None:
        pass

    def discard(self, url: str) -> None:
        pass


def displace(
    waiting: list[dict],
    run: Callable[..., Any],
    displaced: Any,
    removed: list[dict],
    steps: list,
    lift: bool,
) -> None:
    for pull in waiting:
        displaced.add(pull)
    for pull in reversed(waiting):
        current = graphql(STATE, {"url": pull["url"]}, run)["resource"]
        if current["mergeQueueEntry"] is not None and (lift or current["mergeQueueEntry"]["state"] == "QUEUED"):
            removed.append(pull)
            steps.append(["dequeue", pull["url"]])
            graphql(DEQUEUE, {"id": pull["id"]}, run)
        else:
            displaced.discard(pull["url"])


def restore(removed: list[dict], run: Callable[..., Any], displaced: Any, steps: list, errors: list) -> list[str]:
    restored = []
    for pull in reversed(removed):
        try:
            current = graphql(STATE, {"url": pull["url"]}, run)["resource"]
            if current["mergeQueueEntry"] is None:
                staged_compatibility.require(pull["url"], pull["headRefOid"], current.get("body") or "", run)
                steps.append(["restore", pull["url"]])
                queue_admission.enqueue(
                    lambda: building(pull["url"], run),
                    lambda: graphql(QUEUE, {"id": pull["id"], "head": pull["headRefOid"]}, run),
                    restoring=True,
                )
                restored.append(pull["url"])
            displaced.discard(pull["url"])
        except SwarmError as exc:
            errors.append(f"could not restore {pull['url']}: {exc}")
            break
    return restored


def prioritize(
    url: str,
    run: Callable[..., Any] = subprocess.run,
    journal: Any = None,
    ahead: Collection[str] = (),
    displaced: Any = None,
    lab: Callable[[str], dict[str, Any]] | None = None,
    lift: bool = False,
) -> dict[str, Any]:
    """Move the pull request to the front of the dev merge queue, restore every entry it displaced in order and mark
    its head hotfix through ``lab``, whether or not a queue step failed; the journal's priority record carries the
    queue steps and the lab's acknowledgement under ``lab``."""
    displaced = displaced or Untracked()
    raw = graphql(STATE, {"url": url}, run)["resource"]
    if not raw or raw["baseRefName"] != "dev" or raw["state"] != "OPEN":
        raise SwarmError("queue priority requires an open pull request into dev")
    if raw.get("isDraft"):
        raise SwarmError("queue priority requires a ready pull request")
    if raw["repository"]["mergeQueue"] is None:
        raise SwarmError("queue priority requires a dev merge queue")
    staged_compatibility.require(url, raw["headRefOid"], raw.get("body") or "", run)
    require_green(url, raw["headRefOid"], run)
    if raw["mergeQueueEntry"] is None and (waiting := queue_admission.held(lambda: building(url, run))):
        return {"url": url, "displaced": [], "errors": [], **waiting}
    displacing, behind = waiting_around(url, raw["id"], run, lift=lift)
    waiting = [pull for pull in [*displacing, *behind] if pull["url"] not in ahead]
    before = journal.groups() if journal is not None else None
    errors = []
    steps = []
    acknowledged = None
    try:
        removed = []
        try:
            displace(waiting, run, displaced, removed, steps, lift=lift)
        except SwarmError as exc:
            errors.append(str(exc))
        target_queued = raw["mergeQueueEntry"] is not None
        if not errors or target_queued:
            try:
                current = graphql(STATE, {"url": url}, run)["resource"]
                if current["mergeQueueEntry"] is None:
                    steps.append(["queue", url])
                    queued = queue_admission.enqueue(
                        lambda: building(url, run),
                        lambda: graphql(QUEUE, {"id": raw["id"], "head": raw["headRefOid"]}, run),
                    )
                    if queued.get("waiting"):
                        errors.append(queued["waiting"])
            except SwarmError as exc:
                errors.append(str(exc))
        restored = restore(removed, run, displaced, steps, errors)
        if lab is not None:
            acknowledged = lab(raw["headRefOid"])
        return {"url": url, "displaced": restored, "errors": errors, "lab": acknowledged}
    finally:
        if journal is not None:
            journal.write(
                "priority",
                url,
                raw["headRefOid"],
                before,
                journal.groups(),
                errors,
                steps=steps,
                lab=acknowledged,
                batching={"head": raw["headRefOid"], "files": raw.get("changedFiles"), "exempt": "priority"},
            )
