import ast
import base64
import contextlib
import io
import itertools
import json
import logging
import re
import shlex
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import quote

import yaml

from scripts import ci_test_plan, gate_attempt
from scripts.swarm import ci_only_sources, done_gate, github_reads, merge_queue, store
from scripts.swarm.ci_only_sources import EVENTS, Held
from scripts.swarm.store import SwarmError
from scripts.tick.deadline import Deadline, nearest

ALLOWED = ("tests/", "changelog.d/", "feature-map.d/")
ARTIFACT = re.compile(r"proof-reports-leg-(\d+)-attempt-(\d+)$")
OUTCOME = re.compile(r"\b(PASSED|SKIPPED|FAILED|ERROR|XFAIL|XPASS)\s+(tests/[^\s:]+)::")
CASE_OUTCOME = re.compile(r"\b(PASSED|SKIPPED|FAILED|ERROR|XFAIL|XPASS)\s+(tests/[^\s]+::[^\s]+)")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
HTTP_STATUS = re.compile(r"\bHTTP(?:/[\d.]+)? (\d{3})\b")
MATRIX = re.compile(r" \([^()]*\)(?= / |$)")
RUNS = 100
ROUNDS = 20
RECORDS = 3
PROOF_S = 90
ALONE = 8
COMPLETE_RULE_TEST = "8e880bfefd4bf4c2b5ccc0ebc74df8b937a3eb91a75ae4b39a3ba382b4c7473a"
CHECKOUT_HEAD = re.compile(r"\[command\][^\n]*git log -1 --format=%H\r?\n[^\n]*?([0-9a-f]{40})(?:\r?\n|$)")
SEEN = "a session or a service may load it"
UNSHOWN = "no changed test, script or job of the landing shows it"
LEFT_OUT = "left out, no dev run can start it"
LASTING = re.compile(r"repos/[^/]+/[^/]+/commits(?:/[0-9a-f]{40}\?|\?sha=[0-9a-f]{40}&)")
CHECKED = (*ci_only_sources.CI_SCRIPTS, *done_gate.PROSE)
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


def _within(deadline: Deadline, read: Callable[[str], Any]) -> Callable[[str], Any]:
    """``read``, refused once the deadline expired."""

    def bounded(path: str) -> Any:
        deadline.live()
        return read(path)

    return bounded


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


@dataclass
class _Files:
    """What the commits of a landing changed: tests, scripts, edits of workflows and actions, and every other CI file,
    removed ones too, which nothing shows by itself. The commits are sorted in newest first: ``oldest`` and ``newest``
    are what the first and the last of them did to a file."""

    tests: set[str] = field(default_factory=set[str])
    scripts: set[str] = field(default_factory=set[str])
    edits: set[ci_only_sources.Edit] = field(default_factory=set[ci_only_sources.Edit])
    loose: set[str] = field(default_factory=set[str])
    oldest: dict[str, str] = field(default_factory=dict[str, str])
    newest: dict[str, str] = field(default_factory=dict[str, str])


def _collect(rows: list[dict[str, Any]], sha: str, into: _Files) -> Held | None:
    """Sort the files of one commit, or name the first that needs a session check."""
    if not rows:
        raise ValueError("a commit without files")
    for row in rows:
        name, previous = row["filename"], row.get("previous_filename") or ""
        for path, did in ((name, row.get("status") or ""), (previous, "removed")):
            into.newest.setdefault(path, did)
            into.oldest[path] = did
            if PurePosixPath(path).name in (*done_gate.INSTRUCTIONS, "SKILL.md"):
                return Held(path, SEEN)
            if path.startswith(done_gate.RULES):
                into.tests.add(path)
            elif path and not (path.startswith(ALLOWED) or path == "feature-map.json" or _page(path)):
                if path.endswith(ci_only_sources.SCRIPTS):
                    into.scripts.add(path)
                elif path.startswith(ci_only_sources.CI) and not path.endswith(CHECKED):
                    into.loose.add(path)
                else:
                    return Held(path, SEEN)
        if name.startswith("tests/"):
            into.tests.add(name)
        if row.get("status") != "removed" and (ci_only_sources.is_workflow(name) or ci_only_sources.is_action(name)):
            into.edits.add(ci_only_sources.Edit(name, sha, "" if row.get("status") == "added" else previous or name))
    return None


def _owns(task: dict[str, Any], message: str) -> bool:
    return done_gate.names_task({"id": task["id"]}, message, "")


def _born(task: dict[str, Any]) -> Any:
    """When the task was added, in milliseconds, as the ledger's event or the task itself says; 0 when neither does."""
    return task.get("_history_since") or task.get("added_at") or 0


def _history(task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]) -> str:
    """The list of the commits up to the landed one, since the task or its issue began."""
    root = f"repos/{repo}"
    history = f"{root}/commits?sha={sha}"
    issue = re.fullmatch(rf"https://github.com/{re.escape(repo)}/issues/(\d+)", task.get("issue_url") or "")
    if issue:
        since = read(f"{root}/issues/{issue[1]}")["created_at"]
        history += f"&since={quote(since, safe='')}"
    elif type(born := _born(task)) is int and born > 0:
        since = datetime.fromtimestamp(born // 1000, UTC).isoformat()
        history += f"&since={quote(since, safe='')}"
    return history


def _placed(repo: str, sha: str, files: _Files, read: Callable[[str], Any]) -> ci_only_sources.Placed | Held:
    if not files.scripts and not files.edits:
        return {}
    return ci_only_sources.place(repo, sha, files.scripts, read, files.edits)


def _left_out(placed: ci_only_sources.Placed) -> list[str]:
    """The changed jobs no dev run can start."""
    return sorted(path for path, steps in placed.items() if not steps)


def _gone(repo: str, sha: str, files: _Files, read: Callable[[str], Any]) -> set[str]:
    """The tests the task's own commits added first and removed last, less those the landed commit still lists."""
    gone = {path for path in files.tests if files.oldest[path] == "added" and files.newest[path] == "removed"}
    if not gone:
        return gone
    listed = read(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if listed["truncated"]:
        raise SwarmError("GitHub did not list the whole landed commit")
    return gone - {row["path"] for row in listed["tree"]}


def _changed(
    task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]
) -> tuple[set[str], ci_only_sources.Placed] | Held:
    """The tests, the placed scripts and the changed CI jobs of the task's own commits, or the file that needs a session
    check. The landed commit is judged before the history is read."""
    root, files = f"repos/{repo}", _Files()
    if held := _collect(_pages(f"{root}/commits/{sha}", "files", read), sha, files):
        return held
    found, judged = _placed(repo, sha, files, read), (set(files.scripts), set(files.edits))
    if isinstance(found, Held):
        return found
    history = _history(task, repo, sha, read)
    for page in range(1, 1001):
        rows = read(f"{history}&per_page=100&page={page}")
        for row in rows:
            if row["sha"] != sha and _owns(task, row["commit"]["message"]):
                if held := _collect(_pages(f"{root}/commits/{row['sha']}", "files", read), row["sha"], files):
                    return held
        if len(rows) < 100:
            break
    else:
        raise SwarmError("GitHub did not return the complete task landing history")
    files.tests -= _gone(repo, sha, files, read)
    if judged != (files.scripts, files.edits):
        found = _placed(repo, sha, files, read)
    if isinstance(found, Held):
        return found
    others = files.scripts | {path for path in found if ci_only_sources.is_action(path)}
    if (idle := _left_out(found)) and not any(steps for path, steps in found.items() if path not in others):
        return Held(" and ".join(idle), LEFT_OUT)
    if files.loose and not files.tests and not found:
        return Held(min(files.loose), UNSHOWN)
    return files.tests, found


def remembered(kind: str, asked: tuple[object, ...], ask: Callable[[], Any]) -> Any:
    """The JSON answer of ``ask`` about a landed commit or a finished run, which never changes: kept in the swarm store
    under what was asked and the judging code. An ask that raises, or answers None or an empty text, keeps nothing."""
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


def lasting(task: dict[str, Any], read: Callable[[str], Any]) -> Callable[[str], Any]:
    """``read``, asking GitHub once for each page of a commit or of the history up to one, which never change, so a
    judge whose time ended goes on behind the pages it read. Of a history page only the commits that may name the task
    or its issue are kept, and the others as rows that name nothing."""
    issue = str(task.get("issue_url") or "").rpartition("/")[2]
    names = (task["id"], *([f"#{issue}"] if issue else []))

    def files(path: str) -> list[dict[str, str]] | None:
        parts = ("filename", "status", "previous_filename")
        return [{part: row[part] for part in parts if row.get(part)} for row in read(path)["files"]] or None

    def history(path: str) -> dict[str, Any]:
        rows = [(row["sha"], row["commit"]["message"]) for row in read(path)]
        return {"count": len(rows), "named": [row for row in rows if any(name in row[1] for name in names)]}

    def asked(path: str) -> Any:
        if not LASTING.match(path):
            return read(path)
        if "/commits/" in path:
            return {"files": remembered("files", (path,), lambda: files(path)) or []}
        kept = remembered("history", (path, *names), lambda: history(path))
        named = [{"sha": sha, "commit": {"message": message}} for sha, message in kept["named"]]
        return named + [{"sha": "", "commit": {"message": ""}}] * (kept["count"] - len(named))

    return asked


def _landed_change(
    task: dict[str, Any], repo: str, sha: str, read: Callable[[str], Any]
) -> tuple[set[str], ci_only_sources.Placed] | Held:
    """``_changed``, asked of GitHub once for each landing, task, issue and start of its history."""

    def ask() -> dict[str, Any]:
        found = _changed(task, repo, sha, lasting(task, read))
        if isinstance(found, Held):
            return {"held": found}
        tests, placed = found
        return {"tests": sorted(tests), "placed": {path: sorted(steps) for path, steps in placed.items()}}

    asked = (repo, sha, task["id"], task.get("issue_url") or "", _born(task))
    answer = remembered("changed", asked, ask)
    if "held" in answer:
        return Held(*answer["held"])
    placed = {
        path: frozenset(ci_only_sources.Step(*step) for step in steps) for path, steps in answer["placed"].items()
    }
    return set(answer["tests"]), placed


def _recorded_rounds(
    repo: str, before: str, read: Callable[[str], Any], deadline: Deadline
) -> Generator[tuple[dict[str, Any], int]]:
    """The newest full dev rounds that ended by themselves before this time and hold a record, each with its record's
    artifact. GitHub answers an open start of a date range only when it is written as a star."""
    root = f"repos/{repo}/actions"
    query = f"branch=dev&status=completed&created=*..{before}&per_page={ROUNDS}"
    for run in read(f"{root}/workflows/test.yml/runs?{query}")["workflow_runs"][:ROUNDS]:
        deadline.live()
        if not ci_test_plan.recorded_run(run, repo) or not gate_attempt.answered(run) or run["updated_at"] > before:
            continue
        lacks = "no-record", (repo, run["id"], run.get("run_attempt"))
        if remembered(*lacks, lambda: None):
            continue
        artifacts = _pages(f"{root}/runs/{run['id']}/artifacts", "artifacts", read)
        live = {item["name"]: item for item in artifacts if not item["expired"]}
        kept = [live[name] for name in (ci_test_plan.PACKED, "dep-manifest") if name in live]
        if kept and ci_test_plan.COVERAGE <= live.keys():
            yield run, kept[0]["id"]
        else:
            remembered(*lacks, lambda: True)


def _record(
    repo: str, before: str, read: Callable[[str], Any], deadline: Deadline
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    root = f"repos/{repo}/actions"
    for run, artifact in itertools.islice(_recorded_rounds(repo, before, read, deadline), RECORDS):
        jobs = _pages(f"{root}/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs", read)
        passed = {job["name"] for job in jobs if job["conclusion"] == "success"}
        if not (ci_test_plan.UNIT_JOBS <= passed or ci_test_plan.COPY_JOB in passed):
            continue
        data = merge_queue.READER.download(f"{root}/artifacts/{artifact}/zip", deadline=deadline.child(30))
        try:
            manifest = ci_test_plan.read_manifest(data)
        except ci_test_plan.UnusableRecord:
            continue
        if manifest.get("commit") == ci_test_plan.graded_head(run):
            return run, manifest
    return None


def _affected(
    repo: str,
    changed: set[str],
    run: dict[str, Any],
    read: Callable[[str], Any],
    deadline: Deadline,
    kinds: dict[str, bool | None],
) -> tuple[dict[str, set[str]], dict[str, set[str]]] | None:
    """The tests each changed file needs and the test modules that load each changed conftest.py."""
    tests = {
        path: {path}
        for path in changed
        if not path.startswith(done_gate.RULES)
        and (
            kinds.get(path) is True
            or kinds.get(path) is None
            and path.endswith(".py")
            and (
                PurePosixPath(path).name.startswith("test_")
                or path.startswith("tests/")
                and PurePosixPath(path).name != "conftest.py"
            )
        )
    }
    helpers = {path for path in changed if kinds.get(path) is False}
    tests.update({path: set() for path in helpers})
    support = changed - tests.keys()
    if not support:
        return tests, {}

    def ask() -> tuple[dict[str, list[str]], dict[str, list[str]]] | None:
        found = _record(repo, run["created_at"], read, deadline)
        return None if found is None else _consumers(support, found[1])

    answer = remembered("consumers", (repo, run["created_at"], sorted(support)), ask)
    if answer is None:
        return None
    used, loaders = answer
    tests.update({path: set(consumers) for path, consumers in used.items()})
    return tests, {path: set(modules) for path, modules in loaders.items()}


def _consumers(support: set[str], manifest: dict[str, Any]) -> tuple[dict[str, list[str]], dict[str, list[str]]] | None:
    """The tests that read each changed file and the test modules that load each changed conftest.py, by the record of a
    full round, None when a file has neither."""
    units = [unit.partition("::")[0] for unit in manifest["units"]]
    loaded: dict[str, list[str] | None] = manifest.get("loaded", {})
    used: dict[str, list[str]] = {}
    loaders: dict[str, list[str]] = {}
    for path in support:
        consumers = {
            node if path.startswith(done_gate.RULES) else node.partition("::")[0]
            for node, entry in manifest["tests"].items()
            if path in [*entry.get("files", []), *entry.get("outside", []), *(units[index] for index in entry["units"])]
        }
        if path.startswith("tests/") and PurePosixPath(path).name == "conftest.py":
            loaders[path] = sorted(module for module, files in loaded.items() if path in (files or []))
        if not consumers and not loaders.get(path):
            return None
        used[path] = sorted(consumers)
    return used, loaders


def _loader_passed(
    run: dict[str, Any], loaders: set[str], sources: "_Sources", read: Callable[[str], Any], executed: set[str]
) -> bool:
    """Whether a test of a module that loads the fixture passed. The parts of the run that selected such a module and no
    reader were not read yet: their logs are, only when the tests known to have passed do not show one."""

    def passed() -> bool:
        return any(test.partition("::")[0] in loaders for test in executed)

    if loaders and not passed():
        _executed(sources.repo, run, {"": loaders}, read, sources.deadline, set(), executed)
    return passed()


def _report(repo: str, artifact: int, leg: int, deadline: Deadline) -> dict[str, Any]:
    """What the test report of a finished run says it selected and counted, read once."""

    def ask() -> dict[str, Any]:
        content = merge_queue.READER.download(
            f"repos/{repo}/actions/artifacts/{artifact}/zip", deadline=deadline.child(30)
        )
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            record = json.loads(archive.read(f"focused-leg-{leg}.json"))
        told = {name: record[name] for name in ("attempt", "leg", "paths")}
        return {**told, "items": bool(record.get("items")), "counts": record.get("counts")}

    return remembered("report", (repo, artifact), ask)


def _selected(path: str, selected: str) -> bool:
    file = path.partition("::")[0]
    return "::" not in selected and (file == selected or file.startswith(f"{selected.rstrip('/')}/"))


def _log(repo: str, job: int, deadline: Deadline) -> str:
    path = f"repos/{repo}/actions/jobs/{job}/logs"

    def fetch() -> str:
        return str(
            github_reads.rest(
                "swarm.tests_only_proof",
                ["api", path, "--allow-escape-sequences"],
                capture_output=True,
                text=True,
                check=True,
                timeout=deadline.child(30).live(),
            ).stdout
        )

    deadline.live()
    return github_reads.job_log(path, fetch)


def _attempt_jobs(repo: str, run: dict[str, Any], read: Callable[[str], Any]) -> list[dict[str, Any]]:
    """The jobs of one attempt of a finished run, read once."""
    path = f"repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"

    def ask() -> list[dict[str, Any]]:
        return [{part: job.get(part) for part in ("id", "name", "conclusion")} for job in _pages(path, "jobs", read)]

    return remembered("attempt-jobs", (path,), ask)


def _executed(
    repo: str,
    run: dict[str, Any],
    tests: dict[str, set[str]],
    read: Callable[[str], Any],
    deadline: Deadline,
    missing: set[str],
    executed: set[str],
) -> bool:
    root = f"repos/{repo}/actions"
    artifacts = _pages(f"{root}/runs/{run['id']}/artifacts", "artifacts", read)
    jobs = _attempt_jobs(repo, run, read)
    candidates = {test for consumers in tests.values() for test in consumers}
    selected: set[str] = set()
    covered: set[str] = set()
    rejected: set[str] = set()
    for artifact in artifacts:
        deadline.live()
        found = ARTIFACT.fullmatch(artifact["name"])
        if not found or artifact.get("expired") or int(found[2]) != run["run_attempt"]:
            continue
        leg = int(found[1])
        record = _report(repo, artifact["id"], leg, deadline)
        if record["attempt"] != run["run_attempt"] or record["leg"] != leg or not record["items"]:
            continue
        chosen = {path for path in candidates if any(_selected(path, entry) for entry in record["paths"])}
        selected.update(chosen)
        counts = record["counts"]
        if not counts.get("passed") or counts.get("failed") or counts.get("error") or counts.get("errors"):
            continue
        if not chosen and all(tests.values()):
            continue
        for job in jobs:
            matching = job["name"].endswith(f"tests leg {leg}") or leg == 1 and job["name"].startswith("tests-one /")
            if job["conclusion"] != "success" or not matching:
                continue
            log = ANSI.sub("", _log(repo, job["id"], deadline))
            outcomes = [*OUTCOME.findall(log), *CASE_OUTCOME.findall(log)]
            executed.update(
                path
                for outcome, path in outcomes
                if outcome == "PASSED" and any(_selected(path, entry) for entry in record["paths"])
            )
            covered.update(chosen.intersection(path for outcome, path in outcomes if outcome == "PASSED"))
            rejected.update(path for outcome, path in outcomes if outcome != "PASSED")
    covered.difference_update(rejected)
    executed.difference_update(rejected)
    for path, consumers in tests.items():
        required = consumers if path in consumers else consumers.intersection(selected)
        missing.update(required - covered if required else {path})
    return not missing


def _holds(repo: str, sha: str, run: dict[str, Any], read: Callable[[str], Any]) -> bool:
    """Whether the head of a run holds the commit; the swarm store keeps a yes for each pair of them."""
    head = run["head_sha"]

    def ask() -> bool | None:
        return read(f"repos/{repo}/compare/{sha}...{head}")["status"] in ("ahead", "identical") or None

    return head == sha or bool(remembered("holds", (repo, sha, head), ask))


def _proof_reports(repo: str, run: dict[str, Any], read: Callable[[str], Any]) -> list[dict[str, Any]]:
    """The test reports of a finished run, kept for each attempt once GitHub lists any."""

    def ask() -> list[dict[str, Any]] | None:
        answer = read(f"repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100&page=1")
        if answer.get("total_count", len(answer["artifacts"])) > 100:
            return None
        return [
            {"id": artifact["id"], "name": artifact["name"]}
            for artifact in answer["artifacts"]
            if (found := ARTIFACT.fullmatch(artifact["name"]))
            and not artifact.get("expired")
            and int(found[2]) == run["run_attempt"]
        ] or None

    return remembered("reports", (repo, run["id"], run["run_attempt"]), ask) or []


def _proof_selected(
    repo: str, run: dict[str, Any], artifact: dict[str, Any], changed: set[str], deadline: Deadline
) -> bool:
    """Whether a report of a finished run selected a changed file; what it selected is read once."""
    found = ARTIFACT.fullmatch(artifact["name"])
    if found is None:
        return False
    record = _report(repo, artifact["id"], int(found[1]), deadline)
    return (
        record["attempt"] == run["run_attempt"]
        and record["leg"] == int(found[1])
        and any(_selected(path, entry) for path in changed for entry in record["paths"])
    )


def _proof_runs(
    repo: str, sha: str, changed: set[str], read: Callable[[str], Any], deadline: Deadline
) -> Generator[dict[str, Any]]:
    query = "branch=dev&event=workflow_dispatch&status=success&per_page=20"
    from scripts.swarm import push_test_proof

    try:
        runs = read(f"repos/{repo}/actions/workflows/proofs.yml/runs?{query}")["workflow_runs"]
    except UNREADABLE as error:
        if repo.rsplit("/", 1)[-1] != "agentihooks" and _why(error) == "GitHub answered 404":
            raise push_test_proof.MissingWorkflow from error
        raise
    candidates: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for run in runs[:20]:
        found = run["head_branch"], run["event"], run["status"], run["conclusion"]
        if found == ("dev", "workflow_dispatch", "completed", "success") and _holds(repo, sha, run, read):
            candidates.append((run, _proof_reports(repo, run, read)))
    remaining = 20
    for run, reports in sorted(candidates, key=lambda candidate: len(candidate[1])):
        for artifact in reports:
            if not remaining:
                return
            remaining -= 1
            try:
                selected = _proof_selected(repo, run, artifact, changed, deadline)
            except UNREADABLE:
                continue
            if selected:
                yield run
                break


def _green_runs(
    repo: str,
    sha: str,
    read: Callable[[str], Any],
    workflows: tuple[tuple[str, str], ...] = (("dev-push.yml", "push"), ("proofs.yml", "workflow_dispatch")),
) -> Generator[dict[str, Any]]:
    """The green dev runs of the landed commit itself and the newest ones of a later dev, up to the first without the
    commit, in turn."""

    def listed(scope: str) -> Generator[dict[str, Any]]:
        for workflow, event in workflows:
            query = f"{scope}branch=dev&event={event}&status=success&per_page=20"
            for run in read(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]:
                found = run["head_branch"], run["event"], run["status"], run["conclusion"]
                if found == ("dev", event, "completed", "success"):
                    yield run

    def newest() -> Generator[dict[str, Any]]:
        ordered = sorted(listed(""), key=lambda run: run["created_at"], reverse=True)
        yield from itertools.takewhile(lambda run: _holds(repo, sha, run, read), ordered)

    seen: set[int] = set()
    for run in itertools.chain.from_iterable(itertools.zip_longest(listed(f"head_sha={sha}&"), newest())):
        if run is None or run["id"] in seen:
            continue
        seen.add(run["id"])
        if _holds(repo, sha, run, read):
            yield run


def _finished_runs(
    repo: str, sha: str, workflow: str, read: Callable[[str], Any]
) -> Generator[tuple[str, dict[str, Any]]]:
    """The dev runs of a workflow that hold the commit and ended by themselves, those of the commit itself first, then
    the newest. GitHub lists runs newest first, so the first one without the commit ends the search."""
    seen: set[int] = set()
    name = PurePosixPath(workflow).name
    for scope in (f"head_sha={sha}&", ""):
        query = f"{scope}branch=dev&status=completed&per_page={RUNS}"
        for run in read(f"repos/{repo}/actions/workflows/{name}/runs?{query}")["workflow_runs"]:
            ended = run["status"] == "completed" and run["conclusion"] in ("success", "failure")
            if run["id"] not in seen and run["head_branch"] == "dev" and run["event"] in EVENTS and ended:
                if not _holds(repo, sha, run, read):
                    return
                seen.add(run["id"])
                yield workflow, run


def _ran_jobs(repo: str, run: dict[str, Any], read: Callable[[str], Any]) -> list[dict[str, Any]]:
    """The jobs of a finished run that were not skipped, each with its green steps, read once for each attempt."""

    def ask() -> list[dict[str, Any]]:
        return [
            {
                "id": job.get("id"),
                "name": job["name"],
                "conclusion": job["conclusion"],
                "steps": [step for step in job.get("steps", []) if step["conclusion"] == "success"],
            }
            for job in _pages(f"repos/{repo}/actions/runs/{run['id']}/jobs", "jobs", read)
            if job["conclusion"] != "skipped"
        ]

    return remembered("jobs", (repo, run["id"], run.get("run_attempt")), ask)


def _like(written: str, shown: str) -> bool:
    parts = ci_only_sources.EXPRESSION.split(written)
    return bool(re.fullmatch(".*".join(re.escape(part) for part in parts), shown))


def _named(written: str, shown: str) -> bool:
    """Whether a run shows a job of that name, with or without the values of its matrix."""
    return _like(written, shown) or _like(written, MATRIX.sub("", shown))


def _ran(step: ci_only_sources.Step, job: dict[str, Any]) -> bool:
    """Whether a job of a run is the step's job and it and the step are green."""
    if job["conclusion"] != "success" or not _named(step.job, job["name"]):
        return False
    shown: list[dict[str, Any]] = job.get("steps") or []
    return not step.name or any(one["conclusion"] == "success" and _like(step.name, one["name"]) for one in shown)


def _shows(step: ci_only_sources.Step, jobs: list[dict[str, Any]]) -> bool:
    """Whether the jobs a run did not skip hold the step's job green, and none red among those it is asked with."""
    red = [job for job in jobs if job["conclusion"] != "success" and step.among and _named(step.among, job["name"])]
    return not red and any(_ran(step, job) for job in jobs)


def _unrun(repo: str, sha: str, placed: ci_only_sources.Placed, read: Callable[[str], Any]) -> set[str]:
    """The scripts and changed jobs no green job on dev ran since the commit. A run may be red for another job. Each
    workflow gives one run in turn, so one with many runs that skip the job does not hold up the others."""
    shown = {path: ("ran", (repo, sha, path, sorted(steps))) for path, steps in placed.items()}
    left = {path for path, steps in placed.items() if steps and not remembered(*shown[path], lambda: None)}
    workflows = sorted({step.workflow for path in left for step in placed[path]})
    runs = [itertools.islice(_finished_runs(repo, sha, workflow, read), RUNS) for workflow in workflows]
    for found in itertools.chain.from_iterable(itertools.zip_longest(*runs)):
        if not left:
            break
        if found is None:
            continue
        workflow, run = found
        waiting = {path: [step for step in placed[path] if step.workflow == workflow] for path in left}
        if any(waiting.values()):
            jobs = _ran_jobs(repo, run, read)
            ran = {path for path, steps in waiting.items() if any(_shows(step, jobs) for step in steps)}
            for path in ran:
                remembered(*shown[path], lambda: True)
            left -= ran
    return left


def _needs_run(task: dict[str, Any], ran: list[str]) -> str:
    return f"tasks/{task['id']} needs a green dev run that executed {' and '.join(ran)} before it closes"


def scripts_shown(
    task: dict[str, Any], repo: str, sha: str, paths: Iterable[str], read: Callable[[str], Any]
) -> str | Held:
    """Empty when a green job on dev ran each of these landed files, else the run they need or the file that needs a
    session check. Raises a timeout when GitHub did not show it in PROOF_S, or in the time
    the caller is held to."""
    read = _within(nearest(Deadline.after(PROOF_S)), read)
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


def _first_subprocess_call(node: ast.FunctionDef) -> ast.Call | None:
    if not node.body or not isinstance(node.body[0], ast.Expr):
        return None
    call = node.body[0].value
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return None
    target = call.func.value
    if isinstance(target, ast.Name) and target.id == "subprocess" and call.func.attr == "run":
        return call
    return None


def _scanner_call(tree: ast.Module, name: str) -> ast.Call | None:
    imported = any(
        isinstance(node, ast.Import) and any(alias.name == "subprocess" and not alias.asname for alias in node.names)
        for node in tree.body
    )
    if not imported:
        return None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name.partition("[")[0]:
            return _first_subprocess_call(node)
    return None


def _scanner_words(call: ast.Call) -> list[str] | None:
    checked = any(
        kw.arg == "check" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in call.keywords
    )
    try:
        value = ast.literal_eval(call.args[0])
    except (ValueError, TypeError, IndexError):
        return None
    if not checked or not isinstance(value, list):
        return None
    words = cast(list[Any], value)
    return cast(list[str], words) if all(isinstance(word, str) for word in words) else None


class _Sources:
    """The files of a commit, from its source archive, or a changed test file by itself when ``ask`` is given."""

    def __init__(self, repo: str, sha: str, deadline: Deadline, ask: Callable[[str], Any] | None = None) -> None:
        self.repo = repo
        self.sha = sha
        self.deadline = deadline
        self.ask = ask
        self.trees: dict[str, ast.Module | None] = {}
        self.files: dict[str, bytes] | None = None
        self.unread = ""

    def read(self, path: str) -> ast.Module | None:
        if self.files is None:
            self.files = {}
            try:
                data = merge_queue.READER.download(
                    f"repos/{self.repo}/tarball/{quote(self.sha, safe='')}", deadline=self.deadline.child(30)
                )
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:  # NOSONAR
                    size = 0
                    for index, entry in enumerate(archive):
                        self.deadline.live()
                        size += entry.size
                        if index >= 50_000 or size > 256 * 1024 * 1024:
                            raise ValueError("source archive exceeds its count or size limit")
                        name = entry.name.partition("/")[2]
                        if entry.isfile() and (
                            name.startswith("tests/")
                            and name.endswith(".py")
                            or name.startswith((*done_gate.RULES, ci_only_sources.WORKFLOWS))
                        ):
                            source = archive.extractfile(entry)
                            if source is not None:
                                self.files[name] = source.read()
            except (OSError, subprocess.SubprocessError, ValueError, tarfile.TarError) as error:
                self.files, self.unread = {}, _why(error)
        if path not in self.trees:
            tree = None
            try:
                tree = ast.parse(self.files[path])
            except (ValueError, KeyError, SyntaxError):
                pass
            self.trees[path] = tree
        return self.trees[path]

    def alone(self, path: str) -> ast.Module | None:
        """One file without the archive; None when GitHub gave no content for it, as for one above its size limit."""
        if self.ask is None or self.files is not None:
            return None
        try:
            answer = self.ask(f"repos/{self.repo}/contents/{quote(path)}?ref={quote(self.sha, safe='')}")
            return ast.parse(base64.b64decode(answer["content"])) if answer["content"] else None
        except (*UNREADABLE, SyntaxError):
            return None

    def unread_note(self) -> str:
        return f", and its source archive was not read, {self.unread}" if self.unread else ""

    def tests(self, path: str) -> bool | None:
        if not path.startswith("tests/") or not path.endswith(".py") or PurePosixPath(path).name == "conftest.py":
            return None

        def ask() -> bool | None:
            tree = self.alone(path) or self.read(path)
            return None if tree is None else self._holds_tests(tree)

        return remembered("holds-tests", (self.repo, self.sha, path), ask)

    @staticmethod
    def _holds_tests(tree: ast.Module) -> bool:
        return any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and (node.name.startswith("test_") or node.name == "runTest")
            or isinstance(node, ast.ClassDef)
            and node.name.startswith("Test")
            or isinstance(node, ast.alias)
            and (node.asname or node.name).startswith("test_")
            for node in ast.walk(tree)
        )

    def imported(self, helper: str, executed: set[str]) -> bool:
        target = PurePosixPath(helper).with_suffix("")
        module = ".".join(target.parts[:-1] if target.name == "__init__" else target.parts)
        for path in sorted(executed):
            self.deadline.live()
            if not path.startswith("tests/") or not path.endswith(".py") or path == helper:
                continue
            tree = self.read(path)
            if tree is None:
                continue
            package = PurePosixPath(path).parent.parts
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == module for alias in node.names):
                    return True
                if not isinstance(node, ast.ImportFrom) or node.level > len(package):
                    continue
                prefix = ".".join(package[: len(package) - node.level + 1]) if node.level else ""
                base = ".".join(part for part in (prefix, node.module) if part)
                if base == module or any(f"{base}.{alias.name}" == module for alias in node.names):
                    return True
        return False

    def scanner(self, case: str, path: str) -> bool:
        file, _, name = case.partition("::")
        tree = self.read(file)
        if tree is None or "::" in name:
            return False
        call = _scanner_call(tree, name)
        words = _scanner_words(call) if call is not None else None
        return words is not None and _scan_command(shlex.join(words), _scan_target(path, self.files or {}))


def _why(error: Exception) -> str:
    """Why a read gave nothing. The text of the error itself may hold a signed address or a header, so it stays out."""
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return "time was up"
    said: list[Any] = [str(error)]
    if isinstance(error, subprocess.CalledProcessError):
        said = [error.stderr, error.stdout]
    for part in said:
        if status := HTTP_STATUS.search(part.decode(errors="replace") if isinstance(part, bytes) else part or ""):
            return f"GitHub answered {status[1]}"
    if isinstance(error, subprocess.CalledProcessError):
        return f"the GitHub command ended with code {error.returncode}"
    return f"its content was not usable ({type(error).__name__})"


def _rule_consumers(affected: dict[str, set[str]], sources: _Sources) -> dict[str, set[str]]:
    return {
        path: {case for case in consumers if sources.scanner(case, path)}
        if path.startswith(done_gate.RULES)
        else consumers
        for path, consumers in affected.items()
    }


def _judged(
    run: dict[str, Any], changed: set[str], sources: "_Sources", read: Callable[[str], Any]
) -> tuple[set[str] | None, str]:
    """The changed files a green run does not show, None when that could not be told, and why it does not count."""
    repo, deadline = sources.repo, sources.deadline
    kinds = {path: sources.tests(path) for path in sorted(changed)}
    found = _affected(repo, changed, run, read, deadline, kinds)
    if found is None:
        return None, "no readable record of a full test run tells which tests use the changed files"
    affected, loaders = _rule_consumers(found[0], sources), found[1]
    missing: set[str] = set()
    executed: set[str] = set()
    try:
        if not affected or _executed(repo, run, affected, read, deadline, missing, executed):
            return set(), ""
        missing = {path for path in missing if kinds.get(path) is not False or not sources.imported(path, executed)}
        for path in sorted(missing & loaders.keys()):
            if _loader_passed(run, loaders[path], sources, read, executed):
                missing.discard(path)
        missing.update(
            path for path, consumers in affected.items() if path.startswith(done_gate.RULES) and consumers & missing
        )
    except UNREADABLE as error:
        return None, f"its test report was not read, {_why(error)}{sources.unread_note()}"
    return missing, f"it did not execute {', '.join(sorted(missing))}{sources.unread_note()}"


def _scan_document(content: bytes) -> dict[Any, Any]:
    try:
        body = yaml.safe_load(content)
    except yaml.YAMLError:
        return {}
    return cast(dict[Any, Any], body) if isinstance(body, dict) else {}


def _scan_checkout(job: dict[str, Any]) -> bool | None:
    taken: list[dict[str, Any]] = [
        step.get("with") or {}
        for step in job.get("steps", [])
        if str(step.get("uses") or "").startswith("actions/checkout@")
    ]
    if any(entry.get("repository") for entry in taken):
        return None
    return all(bool(ci_only_sources.OWN_REF.fullmatch(str(entry.get("ref") or ""))) for entry in taken)


def _scan_target(path: str, files: dict[str, bytes]) -> str:
    stem = str(PurePosixPath(path).with_suffix(""))
    for suffix in (".yml", ".yaml"):
        rule = stem + suffix
        if rule not in files or stem + ".py" not in files or path not in (rule, stem + ".py"):
            continue
        body = _scan_document(files[rule])
        ids = [str(item.get("id") or "") for item in body.get("rules", [])]
        fixture = files[stem + ".py"].decode()
        if ids and all(name and re.search(rf"(?m)^\s*#\s*ruleid:\s*{re.escape(name)}\s*$", fixture) for name in ids):
            return rule
    return ""


def _scan_command(command: str, rule: str) -> bool:
    try:
        words = shlex.split(command, comments=True)
    except ValueError:
        return False
    if not rule or not words or words[0] != "semgrep" or "--strict" not in words:
        return False
    if not (words[1:2] == ["test"] or "--test" in words) or re.search(r"[;&|<>]", command):
        return False
    return any(
        rule == word or rule.startswith(word.rstrip("/") + "/") for word in words[1:] if not word.startswith("-")
    )


def _copied_targets(command: str, rules: set[str], files: dict[str, bytes]) -> set[str]:
    for folder in done_gate.RULES:
        normalized = command.replace(folder.rstrip("/"), "__RULE_FOLDER__")
        if sha256(normalized.encode()).hexdigest() == COMPLETE_RULE_TEST:
            return {path for path in rules if path.startswith(folder) and _scan_target(path, files)}
    return set()


def _scan_targets(step: dict[str, Any], rules: set[str], files: dict[str, bytes]) -> set[str]:
    lines = str(step.get("run") or "").strip().splitlines()
    if str(step.get("working-directory") or ".") not in (".", "./"):
        return set()
    if len(lines) != 1:
        return _copied_targets(str(step.get("run") or ""), rules, files)
    return {path for path in rules if _scan_command(lines[0], _scan_target(path, files))}


def _scan_steps(
    workflows: dict[str, dict[Any, Any]],
    workflow: str,
    rules: set[str],
    files: dict[str, bytes],
    below: tuple[str, ...] = (),
) -> Generator[tuple[str, ci_only_sources.Step, bool]]:
    if workflow in below or len(below) >= 10:
        return
    for key, job in workflows.get(workflow, {}).get("jobs", {}).items():
        own = _scan_checkout(job)
        if job.get("continue-on-error") or own is None:
            continue
        name = str(job.get("name") or key)
        called = str(job.get("uses") or "").removeprefix("./")
        if called in workflows:
            for path, step, held in _scan_steps(workflows, called, rules, files, (*below, workflow)):
                yield path, ci_only_sources.Step(workflow, name + " / " + step.job, step.name), own and held
        for step in job.get("steps", []):
            if step.get("continue-on-error") or not step.get("name"):
                continue
            for path in _scan_targets(step, rules, files):
                yield path, ci_only_sources.Step(workflow, name, str(step["name"])), own


def _scan_job_shown(
    repo: str,
    run: dict[str, Any],
    step: ci_only_sources.Step,
    own: bool,
    jobs: list[dict[str, Any]],
    deadline: Deadline,
) -> bool:
    for job in jobs:
        if not _ran(step, job):
            continue
        if own:
            return True
        if job.get("id"):
            log = ANSI.sub("", _log(repo, job["id"], deadline))
            if CHECKOUT_HEAD.findall(log) == [run["head_sha"]]:
                return True
    return False


def _scan_shown(run: dict[str, Any], rules: set[str], sources: _Sources, read: Callable[[str], Any]) -> set[str]:
    workflow = str(run.get("path") or run.get("_scan_workflow") or "").split("@")[0]
    if not workflow:
        return set()
    sources.read("")
    files = sources.files or {}
    workflows = {
        path: _scan_document(text)
        for path, text in files.items()
        if path.startswith(ci_only_sources.WORKFLOWS) and path.endswith(ci_only_sources.YAML)
    }
    steps = list(_scan_steps(workflows, workflow, rules, files))
    if not steps:
        return set()
    jobs = _ran_jobs(sources.repo, run, read)
    return {path for path, step, own in steps if _scan_job_shown(sources.repo, run, step, own, jobs, sources.deadline)}


def _scan_candidate(repo: str, workflow: str, run: dict[str, Any], read: Callable[[str], Any]) -> bool:
    if PurePosixPath(workflow).name != "proofs.yml":
        return True
    return any(
        job["conclusion"] == "success" and "semgrep" in str(job["name"]).casefold()
        for job in _ran_jobs(repo, run, read)
    )


def _scan_runs(repo: str, sha: str, read: Callable[[str], Any]) -> Generator[dict[str, Any]]:
    shown = 0
    for name in (".github/workflows/test.yml", ".github/workflows/semgrep.yml", ".github/workflows/proofs.yml"):
        for workflow, run in itertools.islice(_finished_runs(repo, sha, name, read), 20):
            if run["conclusion"] != "success" or not _scan_candidate(repo, workflow, run, read):
                continue
            yield {**run, "_scan_workflow": workflow}
            shown += 1
            if shown >= 4:
                return


def _scan_until(
    repo: str, sha: str, read: Callable[[str], Any], needed: Callable[[], bool]
) -> Generator[dict[str, Any]]:
    for run in _scan_runs(repo, sha, read):
        yield run
        if not needed():
            return


def _rules_unproved(
    run: dict[str, Any], rules: set[str], sources: _Sources, read: Callable[[str], Any]
) -> tuple[set[str], str]:
    waiting = rules - _scan_shown(run, rules, sources, read)
    if not waiting:
        return set(), ""
    missing, why = _judged(run, waiting, sources, read)
    return waiting if missing is None else waiting & missing, why


def _rules_missing(
    repo: str, sha: str, changed: set[str], read: Callable[[str], Any], deadline: Deadline
) -> tuple[set[str], list[str]]:
    rules = {path for path in changed if path.startswith(done_gate.RULES)}
    tests = changed - rules
    pending, needed = set(tests), set(rules)
    looked: list[str] = []
    seen: set[int] = set()
    snapshots: dict[str, _Sources] = {}
    runs = itertools.chain(
        _scan_until(repo, sha, read, lambda: bool(needed)),
        itertools.islice(_proof_runs(repo, sha, changed, read, deadline), 4),
        itertools.islice(_green_runs(repo, sha, read), 4),
    )
    try:
        for run in runs:
            if run["id"] in seen:
                continue
            seen.add(run["id"])
            source = snapshots.setdefault(run["head_sha"], _Sources(repo, run["head_sha"], deadline))
            if pending:
                missing, why = _judged(run, tests, source, read)
                if missing is not None and len(missing) <= len(pending):
                    pending = missing
                looked.append(f"run {run['id']}: {why}" if why else f"run {run['id']}: changed tests passed")
            needed, why = _rules_unproved(run, needed, source, read)
            if why:
                looked.append(f"run {run['id']}: {why}")
            if not pending and not needed:
                return set(), []
    except UNREADABLE as error:
        looked.append(f"the search for rule evidence stopped, {_why(error)}")
    return pending | needed, looked or ["no green dev run holds the landed commit"]


def _missing(
    repo: str, sha: str, changed: set[str], read: Callable[[str], Any], deadline: Deadline
) -> tuple[set[str], list[str]]:
    """The changed files no green dev run shows, and each run that was looked at with why it did not count."""
    from scripts.swarm import push_test_proof

    if any(path.startswith(done_gate.RULES) for path in changed):
        return _rules_missing(repo, sha, changed, read, deadline)
    alone = read if len(changed) <= ALONE else None
    pending, looked = changed, list[str]()
    snapshots: dict[str, _Sources] = {}
    seen: set[int] = set()
    proofs = itertools.islice(_proof_runs(repo, sha, changed, read, deadline), 4)
    fallback = itertools.islice(_green_runs(repo, sha, read), 4)
    try:
        for run in itertools.chain(proofs, fallback):
            if run["id"] in seen:
                continue
            seen.add(run["id"])
            sources = snapshots.setdefault(run["head_sha"], _Sources(repo, run["head_sha"], deadline, alone))
            try:
                missing, why = _judged(run, changed, sources, read)
            except UNREADABLE as error:
                looked.append(f"run {run['id']}: the record of a full test run was not read, {_why(error)}")
                return pending, looked
            if missing is not None and not missing:
                return set(), []
            looked.append(f"run {run['id']}: {why}")
            if missing is not None and len(missing) <= len(pending):
                pending = missing
    except push_test_proof.MissingWorkflow:
        try:
            return push_test_proof.missing(
                changed,
                itertools.islice(_green_runs(repo, sha, read, (("dev-push.yml", "push"),)), 4),
                lambda run: _attempt_jobs(repo, run, read),
                lambda job: ANSI.sub("", _log(repo, job, deadline)),
            )
        except UNREADABLE as error:
            return pending, [f"the search for green dev pushes stopped, {_why(error)}"]
    except UNREADABLE as error:
        return pending, [*looked, f"the search for green dev runs stopped, {_why(error)}"]
    return pending, looked or ["no green dev run holds the landed commit"]


def require(task: dict[str, Any], read: Callable[[str], Any]) -> str | Held | None:
    """Empty when dev runs show the whole landing, else the run it needs, the file that needs a session check or that
    the proof did not end in PROOF_S, or in the time the caller is held to; None when GitHub did not answer."""
    from scripts.swarm import fresh_proof

    link = fresh_proof.COMMIT_RE.match(task.get("pr_url") or "")
    if link is None:
        return None
    repo, sha = link.groups()
    deadline = nearest(Deadline.after(PROOF_S))
    began, allowed = deadline.clock(), deadline.remaining
    looked: list[str] = []
    spared: list[str] = []
    missing: set[str] = set()
    bounded = _within(deadline, read)
    try:
        landed = _landed_change(task, repo, sha, bounded)
        if isinstance(landed, Held):
            return landed
        tests, placed = landed
        if idle := _left_out(placed):
            spared = [f"{' and '.join(idle)} {LEFT_OUT}"]
        left = _unrun(repo, sha, placed, bounded)
        if not all(path.endswith(ci_only_sources.SCRIPTS) for path in left):
            return "; ".join((_needs_run(task, sorted(left)), *spared))
        if tests or left:
            missing, looked = _missing(repo, sha, tests | left, bounded, deadline)
        if not missing:
            if spared:
                logging.getLogger(__name__).warning("tasks/%s: %s", task["id"], *spared)
            return ""
        looked += spared
        deadline.live()
        refusal = _needs_run(task, sorted(missing))
    except UNREADABLE:
        if not deadline.expired:
            return None
        refusal = (
            f"tasks/{task['id']} stays open: GitHub did not show in {allowed:.0f} seconds what its landing changed and "
            "which dev runs passed, run the same command again, it goes on from the answers that were kept"
        )
    refusal = "; ".join((refusal, *looked))
    logging.getLogger(__name__).warning("%s (%.0f seconds)", refusal, deadline.clock() - began)
    return refusal
