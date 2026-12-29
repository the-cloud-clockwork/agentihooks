import contextlib
import io
import itertools
import json
import re
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Generator, Iterable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from scripts import ci_test_plan
from scripts.swarm import ci_only_sources, done_gate, github_reads, merge_queue, store
from scripts.swarm.ci_only_sources import Held
from scripts.swarm.store import SwarmError
from scripts.tick.deadline import Deadline

ALLOWED = ("tests/", "changelog.d/", "feature-map.d/")
ARTIFACT = re.compile(r"proof-reports-leg-(\d+)-attempt-(\d+)$")
OUTCOME = re.compile(r"\b(PASSED|SKIPPED|FAILED|ERROR|XFAIL|XPASS)\s+(tests/[^\s:]+)::")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
MATRIX = re.compile(r" \([^()]*\)$")
EVENTS = ("push", "workflow_dispatch", "schedule")
RUNS = 10
SEEN = "a session or a service may load it"
JUDGE = sha256(
    b"".join(Path(source).read_bytes() for source in (__file__, done_gate.__file__)) + ci_only_sources.JUDGE.encode()
).hexdigest()
KEPT_S = ci_only_sources.KEPT_S
UNREADABLE = (
    SwarmError,
    OSError,
    subprocess.SubprocessError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    tarfile.TarError,
    zipfile.BadZipFile,
)


def _pages(resource: str, field: str, read: Callable[[str], Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    separator = "&" if "?" in resource else "?"
    for page in range(1, done_gate.PAGES + 1):
        answer = read(f"{resource}{separator}per_page=100&page={page}")
        rows = answer[field] if field else answer
        result.extend(rows)
        if len(rows) < 100:
            return result
    raise SwarmError(f"GitHub did not return the complete {resource}")


def _page(path: str) -> bool:
    page = PurePosixPath(path)
    protected = ("profiles", "rules", "skills", ".github", ".claude", ".codex", ".copilot")
    if page.name in (*done_gate.INSTRUCTIONS, "SKILL.md") or any(part in protected for part in page.parts[:-1]):
        return False
    return path.endswith(done_gate.PROSE) and (
        path.startswith("docs/") or len(page.parts) == 1 or page.name == done_gate.README
    )


def _collect(rows: list[dict[str, Any]], tests: set[str], scripts: set[str]) -> Held | None:
    """Sort the files of one commit into tests and scripts, or name the first that needs a session check."""
    if not rows:
        raise ValueError("a commit without files")
    for row in rows:
        for path in (row["filename"], row.get("previous_filename") or ""):
            if PurePosixPath(path).name in (*done_gate.INSTRUCTIONS, "SKILL.md"):
                return Held(path, SEEN)
            if path and not (path.startswith(ALLOWED) or path == "feature-map.json" or _page(path)):
                if not path.endswith(ci_only_sources.SCRIPTS):
                    return Held(path, SEEN)
                scripts.add(path)
        if row["filename"].startswith("tests/"):
            tests.add(row["filename"])
    return None


def _owns(task: dict[str, Any], message: str) -> bool:
    return done_gate.names_task({"id": task["id"]}, message)


def _changed(
    task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]
) -> tuple[set[str], ci_only_sources.Placed] | Held:
    """The tests and the placed scripts the task's own commits changed, or the file that needs a session check. The
    landed commit is judged before the history is read."""
    root = f"repos/{repo}"
    tests: set[str] = set()
    scripts: set[str] = set()
    if held := _collect(_pages(f"{root}/commits/{sha}", "files", read), tests, scripts):
        return held
    placed = ci_only_sources.place(repo, sha, scripts, read) if scripts else {}
    if isinstance(placed, Held):
        return placed
    history = f"{root}/commits?sha={sha}"
    issue = re.fullmatch(rf"https://github.com/{re.escape(repo)}/issues/(\d+)", task.get("issue_url") or "")
    if issue:
        since = read(f"{root}/issues/{issue[1]}")["created_at"]
        history += f"&since={quote(since, safe='')}"
    elif type(born := task.get("_history_since")) is int and born > 0:
        since = datetime.fromtimestamp(born // 1000, UTC).isoformat()
        history += f"&since={quote(since, safe='')}"
    for page in range(1, 1001):
        rows = read(f"{history}&per_page=100&page={page}")
        for row in rows:
            if row["sha"] != sha and _owns(task, row["commit"]["message"]):
                if held := _collect(_pages(f"{root}/commits/{row['sha']}", "files", read), tests, scripts):
                    return held
        if len(rows) < 100:
            if scripts != set(placed):
                placed = ci_only_sources.place(repo, sha, scripts, read)
            return placed if isinstance(placed, Held) else (tests, placed)
    raise SwarmError("GitHub did not return the complete task landing history")


def remembered(kind: str, asked: tuple[object, ...], ask: Callable[[], Any]) -> Any:
    """The JSON answer of ``ask`` about a landed commit, which never changes: kept in the swarm store under what was
    asked and the judging code. An ask that raises, or answers None or an empty text, keeps nothing."""
    named = sha256(json.dumps(asked).encode()).hexdigest()
    key, client = f"{store.PREFIX}:landing-kept:{JUDGE}:{kind}:{named}", store.shared_client()
    if client is not None:
        with contextlib.suppress(*store.store_errors(), ValueError):
            if (kept := client.get(key)) is not None:
                return json.loads(kept)
    found = ask()
    if client is not None and found is not None and found != "":
        with contextlib.suppress(*store.store_errors()):
            client.set(key, json.dumps(found), ex=KEPT_S)
    return found


def _landed_change(
    task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]
) -> tuple[set[str], ci_only_sources.Placed] | Held:
    """``_changed``, asked of GitHub once for each landing, task, issue and start of its history."""

    def ask() -> dict[str, Any]:
        found = _changed(task, repo, sha, read)
        if isinstance(found, Held):
            return {"held": found}
        tests, placed = found
        return {"tests": sorted(tests), "placed": {path: sorted(steps) for path, steps in placed.items()}}

    asked = (repo, sha, task["id"], task.get("issue_url") or "", task.get("_history_since") or 0)
    answer = remembered("changed", asked, ask)
    if "held" in answer:
        return Held(*answer["held"])
    placed = {
        path: frozenset(ci_only_sources.Step(*step) for step in steps) for path, steps in answer["placed"].items()
    }
    return set(answer["tests"]), placed


def _affected(repo: str, changed: set[str], run: dict[str, Any]) -> set[str] | None:
    tests = {path for path in changed if PurePosixPath(path).name.startswith("test_") and path.endswith(".py")}
    support = changed - tests
    if not support:
        return tests
    found = ci_test_plan.find_record(repo, run["created_at"])
    if found is None:
        return None
    _, manifest = found
    units = [unit.partition("::")[0] for unit in manifest["units"]]
    for path in support:
        consumers = {
            node.partition("::")[0]
            for node, entry in manifest["tests"].items()
            if path in [*entry.get("files", []), *entry.get("outside", []), *(units[index] for index in entry["units"])]
        }
        if not consumers:
            return None
        tests.update(consumers)
    return tests


def _selected(path: str, selected: str) -> bool:
    return "::" not in selected and (path == selected or path.startswith(f"{selected.rstrip('/')}/"))


def _log(repo: str, job: int) -> str:
    path = f"repos/{repo}/actions/jobs/{job}/logs"

    def fetch() -> str:
        return str(
            github_reads.rest(
                "swarm.tests_only_proof",
                ["api", path, "--allow-escape-sequences"],
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            ).stdout
        )

    return github_reads.job_log(path, fetch)


def _executed(repo: str, run: dict[str, Any], tests: set[str], read: Callable[[str], Any]) -> bool:
    root = f"repos/{repo}/actions"
    artifacts = _pages(f"{root}/runs/{run['id']}/artifacts", "artifacts", read)
    jobs = _pages(f"{root}/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs", read)
    covered: set[str] = set()
    for artifact in artifacts:
        found = ARTIFACT.fullmatch(artifact["name"])
        if not found or artifact.get("expired") or int(found[2]) != run["run_attempt"]:
            continue
        leg = int(found[1])
        content = merge_queue.READER.download(f"{root}/artifacts/{artifact['id']}/zip", deadline=Deadline.after(60))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            record = json.loads(archive.read(f"focused-leg-{leg}.json"))
        if record["attempt"] != run["run_attempt"] or record["leg"] != leg or not record["items"]:
            continue
        counts = record["counts"]
        if not counts.get("passed") or counts.get("failed") or counts.get("error") or counts.get("errors"):
            continue
        selected = {path for path in tests if any(_selected(path, entry) for entry in record["paths"])}
        if not selected:
            continue
        for job in jobs:
            matching = job["name"].endswith(f"tests leg {leg}") or leg == 1 and job["name"].startswith("tests-one /")
            if job["conclusion"] != "success" or not matching:
                continue
            outcomes = OUTCOME.findall(ANSI.sub("", _log(repo, job["id"])))
            passed = {path for outcome, path in outcomes if outcome == "PASSED"}
            skipped = {path for outcome, path in outcomes if outcome != "PASSED"}
            covered.update(selected.intersection(passed).difference(skipped))
        if tests <= covered:
            return True
    return False


def _holds(repo: str, sha: str, run: dict[str, Any], read: Callable[[str], Any]) -> bool:
    head = run["head_sha"]
    return head == sha or read(f"repos/{repo}/compare/{sha}...{head}")["status"] in ("ahead", "identical")


def _green_runs(repo: str, sha: str, read: Callable[[str], Any]) -> Generator[dict[str, Any]]:
    """The green dev runs of the landed commit itself, then the newest ones of a later dev."""
    seen: set[int] = set()
    for scope in (f"head_sha={sha}&", ""):
        for workflow, event in (("dev-push.yml", "push"), ("proofs.yml", "workflow_dispatch")):
            query = f"{scope}branch=dev&event={event}&status=success&per_page=20"
            for run in read(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]:
                found = run["head_branch"], run["event"], run["status"], run["conclusion"]
                if run["id"] in seen or found != ("dev", event, "completed", "success"):
                    continue
                seen.add(run["id"])
                if _holds(repo, sha, run, read):
                    yield run


def _finished_runs(
    repo: str, sha: str, workflow: str, read: Callable[[str], Any]
) -> Generator[tuple[str, dict[str, Any]]]:
    """The dev runs of a workflow that ended by themselves and hold the commit, its own first, then the newest."""
    seen: set[int] = set()
    name = PurePosixPath(workflow).name
    for scope in (f"head_sha={sha}&", ""):
        query = f"{scope}branch=dev&status=completed&per_page=20"
        for run in read(f"repos/{repo}/actions/workflows/{name}/runs?{query}")["workflow_runs"]:
            ended = run["status"] == "completed" and run["conclusion"] in ("success", "failure")
            if run["id"] in seen or run["head_branch"] != "dev" or run["event"] not in EVENTS or not ended:
                continue
            seen.add(run["id"])
            if _holds(repo, sha, run, read):
                yield workflow, run


def _like(written: str, shown: str) -> bool:
    return bool(re.fullmatch(".*".join(re.escape(part) for part in EXPRESSION.split(written)), shown))


def _ran(step: ci_only_sources.Step, job: dict[str, Any]) -> bool:
    """Whether a job of a run is the step's job and it and the step are green."""
    if job["conclusion"] != "success" or not _like(step.job, MATRIX.sub("", job["name"])):
        return False
    shown: list[dict[str, Any]] = job.get("steps") or []
    return any(one["conclusion"] == "success" and _like(step.name, one["name"]) for one in shown)


def _unrun(repo: str, sha: str, placed: ci_only_sources.Placed, read: Callable[[str], Any]) -> set[str]:
    """The scripts no green job on dev ran since the commit. A run may be red for another job. Each workflow gives one
    run in turn, so one with many runs that skip the job does not hold up the others."""
    left = set(placed)
    workflows = sorted({step.workflow for steps in placed.values() for step in steps})
    runs = [itertools.islice(_finished_runs(repo, sha, workflow, read), RUNS) for workflow in workflows]
    for found in itertools.chain.from_iterable(itertools.zip_longest(*runs)):
        if not left:
            break
        if found is None:
            continue
        workflow, run = found
        waiting = {path: [step for step in placed[path] if step.workflow == workflow] for path in left}
        if any(waiting.values()):
            jobs = _pages(f"repos/{repo}/actions/runs/{run['id']}/jobs", "jobs", read)
            left -= {path for path, steps in waiting.items() if any(_ran(step, job) for step in steps for job in jobs)}
    return left


def _needs_run(task: dict[str, Any], ran: list[str]) -> str:
    return f"tasks/{task['id']} needs a green dev run that executed {' and '.join(ran)} before it closes"


def scripts_shown(
    task: dict[str, Any], repo: str, sha: str, paths: Iterable[str], read: Callable[[str], Any]
) -> str | Held:
    """Empty when a green job on dev ran each of these landed files, else the run they need or the file that needs a
    session check."""
    scripts: set[str] = set()
    for path in paths:
        if not path.endswith(ci_only_sources.SCRIPTS):
            return Held(path, SEEN)
        scripts.add(path)
    placed = ci_only_sources.place(repo, sha, scripts, read)
    if isinstance(placed, Held):
        return placed
    left = _unrun(repo, sha, placed, read)
    return _needs_run(task, sorted(left)) if left else ""


def require(task: dict[str, Any], read: Callable[[str], Any]) -> str | Held | None:
    from scripts.swarm import fresh_proof

    link = fresh_proof.COMMIT_RE.match(task.get("pr_url") or "")
    if link is None:
        return None
    repo, sha = link.groups()
    left: set[str] = set()
    try:
        landed = _landed_change(task, repo, sha, read)
        if isinstance(landed, Held):
            return landed
        tests, placed = landed
        left = _unrun(repo, sha, placed, read)
        if not tests and not left:
            return ""
        for run in _green_runs(repo, sha, read):
            affected = _affected(repo, tests | left, run)
            if affected is not None and (not affected or _executed(repo, run, affected, read)):
                return ""
    except UNREADABLE:
        return None
    return _needs_run(task, [*(["its changed tests"] if tests else []), *sorted(left)])
