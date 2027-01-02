"""Done on a code or ci task needs its commit on dev or its pull request merged; on any other kind, its recorded pull
request merged, or on an ops, tune or troubleshoot task its commit on dev, unless the proof files the fix instead.

`swarm done` refuses until GitHub shows the commit on dev or reads the pull request as merged. The tick re-reads
the tasks a lane agent marked done in the last day and reopens one whose pull request is not merged, unless its stored
proof holds its own commit on dev; a done from the master or operator stands.
"""

import re
import shlex
from collections.abc import Callable, Generator
from types import MappingProxyType
from typing import Any

from scripts.swarm import ledger_events
from scripts.swarm.ledger_events import COMMIT_LINK
from scripts.swarm.naming import is_worktree, lane_of
from scripts.swarm_ledger import ledger_kinds, ledger_refuted, workflow_task

GATED = ("code", "ci")
MEASURED = ("ops", "tune")
COMMITTED = (*GATED, *MEASURED)
BESIDE_PULL = (*MEASURED, "troubleshoot")
DIRECT = (*GATED, *BESIDE_PULL)
DONE = MappingProxyType({"state": "done", "awaiting": ""})
WORKERS = ("eng", "ci")
MERGED = "MERGED"
MERGE = "merge it, then run swarm done again"
READY = (
    "release the seat with swarm ready <handoff doc> so the swarm merges it, or at manual or assist autonomy run "
    "swarm done again once the operator merges it; give --filed when the fix is proposed instead of made"
)
REFUTED_LANDING = "done_gate.refuted_landing"
UNJUDGED = "cannot close as refuted"
WITH_FIX = "close it with --root-cause, --evidence and --fix"
JUDGE = (
    "Judge a refuted cause: does {link} refute the cause of task {task}? The claim: {claim}. "
    'If it does, run agentihooks api --slug {slug} --as <your name> comment tasks/{task} "Cause refuted: {link}". '
    'If not, comment "Cause stands: <why>" the same way. Then reply to this item.'
)
ASK = "Ask the front door master to judge it, wait for the reply, then run the same done again:"
UNPROVEN = "An unproven cause is not refuted: propose a follow up and close with --filed, or block."
CHART_CI = "deploy/helm/agentihooks-swarm/ci/"
RULES = (".semgrep/", ".semgrep-guards/", ".semgrep-incidents/")
RECORDS = ("changelog.d/", "feature-map.d/", "test-retirements/", "mutation-clearances/")
UNSEEN = ("tests/", "docs/", ".github/", *RECORDS, *RULES, CHART_CI)
FEATURES = "feature-map.json"
REGISTERED = "scripts/feature_checks/registered"
PROSE = (".md", ".rst")
INSTRUCTIONS = ("CLAUDE.md", "AGENTS.md")
README = "README.md"
SHA_LENGTH = 40
PER_PAGE = 100
PAGES = 30
HISTORY = 1000
RECHECK_MS = 24 * 60 * 60_000
SEEN_TTL_S = 2 * 24 * 3600
REOPENED = (
    "Reopened by the swarm: its pull request {url} is {state}, not merged. "
    "A code task that records a pull request stays done only once that pull request merges."
)


def refusal(task: dict, url: str | None, github: Callable[[str], Any]) -> str:
    """Why `swarm done` must refuse this task, or '' when it may close."""
    kind = ledger_kinds.kind(task)
    if url and url in (task.get("past_pulls") or []):
        return f"pull request {url} belongs to this task before it reopened; give the new pull request with --pr <url>"
    if kind not in GATED:
        return _unmerged(url, github, READY) if url and gated(task) else ""
    if task.get("split"):
        return _split_refusal(task, url, github)
    if not url:
        return (
            f"a {kind} task is done only with its merged pull request or its commit on dev: give --pr <url>, or "
            "--commit <GitHub commit link> for a direct landing"
        )
    return _unmerged(url, github)


def numbered_in(task: dict[str, Any], repository: str) -> bool:
    """Whether an issue number in a commit of the repository can mean the task's issue: the repository is the one of
    that issue, of the task's branch or, under the owner of one of them, of a checkout its branches are recorded for."""
    from scripts.swarm.stack import repo_key

    owner, _, name = repo_key(repository).lower().rpartition("/")
    links = (str(task.get("issue_url") or "").partition("/issues/")[0], task.get("branch_repo") or "")
    known = [repo_key(link).lower().rpartition("/") for link in links if link]
    checkouts: dict[str, str] = task.get("repository_branches") or {}
    names = {repo_key(path).rpartition("/")[2].lower() for path in checkouts}
    return (owner, "/", name) in known or (name in names and owner in {found[0] for found in known})


def names_task(task: dict[str, Any], message: str, repository: str) -> bool:
    """Whether the message of a commit in the repository names the task, or the task's issue where its number counts."""
    issue = str(task.get("issue_url") or "").rpartition("/")[2] if numbered_in(task, repository) else ""
    names = [re.escape(task["id"]), *([f"#{issue}"] if issue.isdigit() else [])]
    return bool(re.search(rf"(?<![\w-])(?:{'|'.join(names)})(?![\w-])", message))


def visible(path: str) -> bool:
    """Whether a change to the file can change behaviour an agent or the operator sees: everything but tests, docs,
    release notes, feature records, GitHub workflows, Semgrep rules, test retirements, rulings on mutants, the chart's
    CI scripts and prose that is no agent instruction."""
    folder, _, name = path.rpartition("/")
    if path.startswith(UNSEEN) or path == FEATURES or "/tests/" in path:
        return False
    prose = name.endswith(PROSE) and name not in INSTRUCTIONS
    return not (prose and (not folder or name == README))


def visible_change(task: dict[str, Any], repo: str, ref: str, read: Callable[[str], Any]) -> str:
    """The first file of the task's landing that an agent or the operator sees, or '' when it changed none."""
    return next(visible_files(task, repo, ref, read), "")


def visible_files(task: dict[str, Any], repo: str, ref: str, read: Callable[[str], Any]) -> Generator[str]:
    """The files of the task's landing that an agent or the operator sees.

    ``ref`` is a pull request number or a commit on dev; a commit is judged with those of the HISTORY commits up to it
    that are the task's own, since a direct landing may take several. ``read`` answers one GitHub REST path.
    """
    for row in _landing_files(task, repo, ref, read):
        for path in (row["filename"], row.get("previous_filename") or ""):
            if path and visible(path):
                yield path


def registered_checks(task: dict[str, Any], repo: str, ref: str, read: Callable[[str], Any]) -> list[str]:
    """The fresh session checks the task's landing registered and did not remove again, by name, read as
    ``visible_change`` reads it from the newest commit on."""
    newest: dict[str, bool] = {}
    for row in _landing_files(task, repo, ref, read):
        folder, _, name = row["filename"].rpartition("/")
        if folder == REGISTERED and name.endswith(".py") and not name.startswith("_"):
            check = name.removesuffix(".py").replace("_", "-")
            newest.setdefault(check, row.get("status") != "removed")
    return sorted(check for check, kept in newest.items() if kept)


def _landing_files(task: dict[str, Any], repo: str, ref: str, read: Callable[[str], Any]) -> Generator[dict[str, Any]]:
    """The files a pull request, or a commit and then the task's own commits before it, changed, newest commit first."""
    if ref.isdigit() and len(ref) < SHA_LENGTH:
        yield from _changed_files(f"repos/{repo}/pulls/{ref}/files?", read)
        return
    yield from _changed_files(f"repos/{repo}/commits/{ref}?", read)
    for page in range(1, HISTORY // PER_PAGE + 1):
        history: list[dict[str, Any]] = read(f"repos/{repo}/commits?sha={ref}&per_page={PER_PAGE}&page={page}")
        for row in history:
            if row["sha"] != ref and _own_landing(task, row["commit"]["message"], repo):
                yield from _changed_files(f"repos/{repo}/commits/{row['sha']}?", read)
        if len(history) < PER_PAGE:
            return


def _own_landing(task: dict[str, Any], message: str, repo: str) -> bool:
    """Whether a commit message in the GitHub repository names the task, or the task's issue and no other task."""
    from scripts.swarm.dev_push_watch import TASK

    site = f"https://github.com/{repo}"
    return names_task({"id": task["id"]}, message, site) or (
        names_task(task, message, site) and not TASK.search(message)
    )


def _changed_files(resource: str, read: Callable[[str], Any]) -> Generator[dict[str, Any]]:
    for page in range(1, PAGES + 1):
        answer = read(f"{resource}per_page={PER_PAGE}&page={page}")
        rows: list[dict[str, Any]] = answer["files"] if "/commits/" in resource else answer
        yield from rows
        if len(rows) < PER_PAGE:
            return


def off_dev(task: dict[str, Any], commit: str, landed: Callable[[str], str | None]) -> str:
    """Why a direct landing's commit link is no proof for this task, or '' when dev contains the commit and its message
    names the task or the task's issue. ``landed`` returns the message, '' off dev and None without an answer."""
    kind = ledger_kinds.kind(task)
    if kind not in DIRECT or task.get("split"):
        return (
            "--commit closes only a code, ci, ops, tune or troubleshoot task that is not split; "
            "give the proof its kind needs"
        )
    message = landed(commit)
    if message is None:
        return f"could not read commit {commit} from GitHub; run swarm done again when it answers"
    if not message:
        return (
            f"commit {commit} is not on dev or cannot be read; land it, then run swarm done again with its full link, "
            "https://github.com/<owner>/<repo>/commit/<40 character sha>"
        )
    if not names_task(task, message, commit.partition("/commit/")[0]):
        return (
            f"commit {commit} names neither task {task['id']} nor its issue in its message, so it proves another change"
        )
    return ""


def proven(task: dict[str, Any], proof: dict[str, str]) -> dict[str, Any]:
    """The task with the proof its close is judged by: the one it holds under the one sent, or for a refuted close the
    sent one alone, as the ledger stores it."""
    if ledger_kinds.refuted({"proof": proof}):
        return {**task, "proof": proof}
    held = {key: text for key, text in (task.get("proof") or {}).items() if key not in ledger_refuted.CLEARED}
    return {**task, "proof": {**held, **proof}}


def refuted_landing(store: Any, args: Any, sent: dict[str, Any]) -> None:
    """Refuse a refuted close that gives a landing or whose task records one, while its registered hold is live."""
    from scripts.swarm import hold_expiry
    from scripts.swarm.store import SwarmError

    if not ledger_kinds.refuted(sent) or not hold_expiry.live(store.redis, REFUTED_LANDING):
        return
    if refused := _landed_beside(sent, args.pr or args.commit):
        raise SwarmError(refused)


def _landed_beside(sent: dict[str, Any], given: str) -> str:
    if given:
        return f"a refuted close lands nothing: drop {given}, or {WITH_FIX}"
    for url in filter(None, _pulls(sent)):
        found = None if COMMIT_LINK.fullmatch(url) else ledger_events.view(url)
        state = found.state if found else ""
        if state == MERGED or COMMIT_LINK.fullmatch(url):
            return f"a change landed for this task, {url}: {WITH_FIX}"
        if not state:
            return f"could not read pull request {url} from GitHub; run swarm done again when it answers"
        if state == "OPEN":
            return f"pull request {url} is open and a refuted close lands nothing: close it first"
    return ""


def next_step(refused: Exception, slug: str, sent: dict[str, Any]) -> Exception:
    """The refusal of a close, passed on as it is. The ledger's refusal of a cause no judge refuted also names the
    message to the judge and the wait on the reply."""
    from scripts.inbox.seats import seat_address
    from scripts.swarm.store import MASTER, SwarmError

    if not ledger_kinds.refuted(sent) or ledger_refuted.conflict(sent) or UNJUDGED not in str(refused):
        return refused
    claim, link = (sent["proof"][key].strip() for key in ("refuted", "evidence"))
    text = JUDGE.format(slug=slug, task=sent["id"], claim=claim, link=link)
    message = f"agentihooks msg send {seat_address(slug, MASTER)} {shlex.quote(text)}"
    return SwarmError(
        "\n".join((str(refused), ASK, message, f"agentihooks swarm {slug} wait --on reply <item id>", UNPROVEN))
    )


def landing(task: dict[str, Any], proven: dict[str, Any], pull: str | None, commit: str | None) -> tuple[str, str]:
    """The pull request and the commit a close is judged by, none for a refuted one, which lands nothing. An ops, tune
    or troubleshoot task is also judged by the link it records: a pull request beside the commit given, or the commit
    itself when no link is given and its proof files no fix. A troubleshoot task marked as a fix with no link at all is
    judged by the commit its proof gives as the fix."""
    if ledger_kinds.refuted(proven):
        return "", ""
    recorded = str(task.get("pr_url") or "")
    linked = ledger_kinds.kind(task) in BESIDE_PULL
    direct = bool(COMMIT_LINK.fullmatch(recorded))
    if commit:
        return (recorded if linked and not direct else ""), commit
    if ledger_kinds.kind(task) in DIRECT and direct and not pull and gated(proven):
        return "", recorded
    return pull or recorded, "" if pull or recorded else _fixing_commit(proven)


def _fixing_commit(proven: dict[str, Any]) -> str:
    from scripts.swarm import fresh_proof

    fix = str((proven.get("proof") or {}).get("fix", "")).strip()
    marked = ledger_kinds.kind(proven) == "troubleshoot" and fresh_proof.marked(proven)
    return fix if marked and COMMIT_LINK.fullmatch(fix) else ""


def evidenced(proven: dict[str, Any], proof: dict[str, str], commit: str) -> dict[str, str]:
    """The proof a close writes: a commit is its evidence, beside the evidence text given and what the proof of an ops
    or tune task already holds. A troubleshoot task keeps its whole proof, whose evidence shows the cause."""
    if not commit:
        return proof
    if ledger_kinds.kind(proven) == "troubleshoot":
        return proven["proof"]
    kept: dict[str, str] = proven["proof"] if ledger_kinds.kind(proven) in MEASURED else proof
    given = proof.get("evidence", "")
    return {**kept, "evidence": given if commit in given else f"{given} {commit}".strip()}


def refuse(
    task: dict[str, Any],
    proven: dict[str, Any],
    url: str,
    commit: str,
    pull_reader: Callable[[str], Any],
    landed: Callable[[str], str | None],
) -> str:
    """Why `swarm done` must refuse: `off_dev` for a direct landing's commit, then `refusal` for its pull request."""
    if commit:
        refused = off_dev(task, commit, landed)
        if refused or not url:
            return refused
    return refusal(proven, url, pull_reader)


def gated(task):
    return ledger_kinds.kind(task) in GATED or not str((task.get("proof") or {}).get("filed", "")).strip()


def unproven(kind: str, missing: list[str]) -> str:
    """Why a task of ``kind`` may not close while its proof lacks ``missing``."""
    if kind == "research":
        return (
            "a research task is done only with its proof: "
            "--finding must be a single link to the artifact; put prose in a task comment"
        )
    if kind == "workflow":
        return (
            f"a workflow task is done only when {workflow_task.STATE} in its workspace says passed "
            f"and the judge verdict record {workflow_task.VERDICT} says pass"
        )
    flags = ", ".join("--" + key.replace("_", "-").replace(" or ", " or --") for key in missing)
    link = ", one link when the cause is refuted" if (kind, missing) == ("troubleshoot", ["evidence"]) else ""
    return f"a {kind} task is done only with its proof: give {flags}{link}"


def _unmerged(url, github, then=MERGE):
    found = github(url)
    if found is None:
        return f"could not read pull request {url} from GitHub; run swarm done again when it answers"
    if found.state != MERGED:
        return f"pull request {url} is {found.state.lower()}, not merged; {then}"
    return ""


def _split_refusal(task, url, github):
    bound = _pulls(task, url)
    if len(bound) < len(task["split"]):
        return (
            f"half {len(bound) + 1} of this split task has no pull request yet: record it with swarm pr <url>, "
            "merge it, then run swarm done again"
        )
    for number, pull in enumerate(bound, 1):
        if refused := _unmerged(pull, github):
            return f"half {number} of this split task: {refused}"
    return ""


def require_local(store: object, slug: str, task_id: str) -> None:
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError

    if fencing.authority_held(store, slug, task_id):
        raise SwarmError("distributed final mutations require the controller outcome path")


def require_target(store: object, slug: str, task_id: str, url: str, tasks: list[dict], claimant: str = "") -> None:
    """Refuse a final integration of a pull request the task names nowhere and its claimant did not open, one another
    task names, and one a distributed task names; GitHub is read only for a pull request no task names."""
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger.api.task_list import pull_links

    named = [task for task in tasks if url in pull_links(task)]
    if not any(task["id"] == task_id for task in named) and (named or not _opened(url, claimant)):
        raise SwarmError("final integration must target this task's recorded pull request")
    for task in named:
        require_local(store, slug, task["id"])


def _opened(url: str, claimant: str) -> bool:
    """Whether the pull request's head is one of the branches the worktree script names for the claimant."""
    from scripts.swarm import pull_head

    environ = {"AGENTIHOOKS_AGENT_NAME": claimant}
    return bool(claimant) and is_worktree(pull_head.pull_branch(url).branch, environ)


def recheck_pass(store: Any, slug: str, doc: dict, ledger: Any, now_ms: int, github: Callable[[str], Any]) -> list[str]:
    tasks = {t["id"]: t for t in doc.get("tasks", [])}
    actions = []
    for task_id in _done_by_workers(doc.get("_meta", {}).get("events", []), now_ms):
        task = tasks.get(task_id, {})
        if task.get("state") != "done" or ledger_kinds.kind(task) not in GATED or not task.get("pr_url"):
            continue
        for url in _pulls(task):
            state = _unmerged_state(store, slug, url, github)
            if state and not _landed(store, slug, task):
                ledger.update_task(slug, task_id, {"state": "open", "claimed_by": "", "pr_url": task["pr_url"]})
                ledger.comment(slug, task_id, REOPENED.format(url=url, state=state), by="swarm")
                actions.append(f"task {task_id} reopened, its pull request is {state}")
                break
    return actions


def _landed(store: Any, slug: str, task: dict[str, Any]) -> bool:
    """Whether the task's stored proof holds its own commit on dev, so no older pull request reopens it. A GitHub that
    does not answer counts as yes for this pass; a commit seen on dev is not read again."""
    for link in COMMIT_LINK.finditer((task.get("proof") or {}).get("evidence", "")):
        seen = store.key(slug, "done-landed", task["id"], link[0])
        if store.redis.exists(seen):
            return True
        own = own_commit(task, link[0])
        if own is None:
            return True
        if own:
            store.redis.set(seen, 1, ex=SEEN_TTL_S)
            return True
    return False


def own_commit(task: dict[str, Any], link: str) -> bool | None:
    """Whether dev contains the commit and its message names the task or its issue, None when GitHub did not answer.
    A split task has no commit of its own: its pull requests close it."""
    if task.get("split"):
        return False
    message = ledger_events.landed(link)
    return None if message is None else names_task(task, message, link.partition("/commit/")[0])


def _pulls(task: dict[str, Any], url: str | None = None) -> list[Any]:
    url = url or task.get("pr_url")
    if not task.get("split"):
        return [url]
    bound = list(dict.fromkeys([*(task.get("split_pulls") or []), *([url] if url else [])]))
    return bound[: len(task["split"])]


def _unmerged_state(store, slug, url, github):
    seen = store.key(slug, "done-merged", url)
    if store.redis.exists(seen):
        return ""
    found = github(url)
    if found is None:
        return ""
    if found.state == MERGED:
        store.redis.set(seen, 1, ex=SEEN_TTL_S)
        return ""
    return found.state.lower()


def _done_by_workers(events, now_ms):
    latest = {}
    for event in events:
        if event["kind"] == "task done" and event["target"].startswith("tasks/"):
            latest[event["target"].removeprefix("tasks/")] = event
    return [
        task_id
        for task_id, event in latest.items()
        if now_ms - event["at"] <= RECHECK_MS and lane_of(event["by"]) in WORKERS
    ]
