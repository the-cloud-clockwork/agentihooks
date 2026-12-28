import io
import json
import re
import subprocess
import zipfile
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

from scripts import ci_test_plan
from scripts.swarm import ci_only_sources, done_gate, github_reads, merge_queue
from scripts.swarm.store import SwarmError
from scripts.tick.deadline import Deadline

ALLOWED = ("tests/", "changelog.d/", "feature-map.d/")
ARTIFACT = re.compile(r"proof-reports-leg-(\d+)-attempt-(\d+)$")
OUTCOME = re.compile(r"\b(PASSED|SKIPPED|FAILED|ERROR|XFAIL|XPASS)\s+(tests/[^\s:]+)::")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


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


def _collect(rows: list[dict[str, Any]], changed: set[str], ci: Callable[[], set[str]] | None = None) -> bool:
    eligible: set[str] | None = None
    for row in rows:
        for path in (row["filename"], row.get("previous_filename") or ""):
            if PurePosixPath(path).name in (*done_gate.INSTRUCTIONS, "SKILL.md"):
                return False
            if path and not (path.startswith(ALLOWED) or path == "feature-map.json" or _page(path)):
                if not path.endswith((".py", ".sh")) or ci is None:
                    return False
                if eligible is None:
                    eligible = ci()
                if path not in eligible:
                    return False
        if row["filename"].startswith("tests/") or row["filename"] in (eligible or set()):
            changed.add(row["filename"])
    return bool(rows)


def _owns(task: dict[str, Any], message: str) -> bool:
    return done_gate.names_task({"id": task["id"]}, message)


def _changed(task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]) -> set[str] | None:
    root = f"repos/{repo}"
    files = _pages(f"{root}/commits/{sha}", "files", read)
    changed: set[str] = set()

    if not _collect(files, changed, lambda: ci_only_sources.eligible(repo, sha, read)):
        return None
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
                if not _collect(
                    _pages(f"{root}/commits/{row['sha']}", "files", read),
                    changed,
                    lambda commit=row["sha"]: ci_only_sources.eligible(repo, commit, read),
                ):
                    return None
        if len(rows) < 100:
            return changed
    raise SwarmError("GitHub did not return the complete task landing history")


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
                head = run["head_sha"]
                if head == sha or read(f"repos/{repo}/compare/{sha}...{head}")["status"] in ("ahead", "identical"):
                    yield run


def require(task: dict[str, Any], read: Callable[[str], Any]) -> str | None:
    from scripts.swarm import fresh_proof

    link = fresh_proof.COMMIT_RE.match(task.get("pr_url") or "")
    if link is None:
        return None
    repo, sha = link.groups()
    try:
        tests = _changed(task, repo, sha, read)
        if tests is None:
            return None
        if not tests:
            return ""
        for run in _green_runs(repo, sha, read):
            affected = _affected(repo, tests, run)
            if affected is not None and (not affected or _executed(repo, run, affected, read)):
                return ""
    except (SwarmError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
        return None
    return f"tasks/{task['id']} needs a green dev run that executed its changed tests before it closes"
