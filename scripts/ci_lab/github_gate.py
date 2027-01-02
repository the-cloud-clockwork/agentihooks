import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from threading import Lock
from typing import Any, Protocol

from scripts.ci_gate_dispatch import graded_head
from scripts.ci_lab.delivery import DELIVERY, authoritative_gates, lab_block, needs_whole_grade
from scripts.ci_lab.grade_state import Flags, Plan, State
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import Actions, FetchRefused
from scripts.ci_lab.outcomes import PASSED, UNSERVED
from scripts.ci_lab.units import Priority

OUTPUT = "github-gate-results"
WHOLE = "lab-whole-grade"
WHOLE_EVERY_MS = 10_000
WHOLE_RANKS = {"success": 0, "pending": 1}
VERDICTS = frozenset({"success", "failure"})
RECOVERY = frozenset({"unit-lost", "unit-rerun"})
MUTATION_JOBS = frozenset({"mutation", "mutation-plan", "mutation-stats"})
NOT_DUE = ("kind-due", "helm-kind")
UNGRADED = "\nMutation is not graded here, only in a run of its own."
RUNS = "actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
JOBS_PAGE = 30
PAUSE_S = 15.0


class API(Protocol):
    def json(self, path: str) -> dict[str, Any]: ...


def expected(workflows: Mapping[str, Any], authoritative: Collection[str]) -> tuple[str, ...]:
    jobs = workflows.get("test.yml", {}).get("jobs", {})
    needed = jobs.get("gate-required", {}).get("needs", ())
    names = (needed,) if isinstance(needed, str) else needed
    return tuple(sorted(set(names) - set(authoritative) - RECOVERY))


def conclusion(results: Mapping[str, str]) -> str | None:
    read = {name: value for name, value in results.items() if not name.startswith("_")}
    if not read or "pending" in read.values():
        return None
    due, proof = NOT_DUE
    if read.get(due) == "success" and read.get(proof) == "skipped":
        read[proof] = "success"
    return "success" if all(value == "success" for value in read.values()) else "failure"


Fold = Callable[[str, Mapping[str, Mapping[str, Any]], Flags], bool]
Grades = Callable[[str], Iterable[Mapping[str, Any]]]


def concluded(needs: Mapping[str, Mapping[str, Any]], event: str, flags: Flags, fold: Fold) -> str:
    if fold(event, needs, flags):
        return "success"
    granted = {
        gate: {**record, "result": "success"} if record["result"] == "neutral" else record
        for gate, record in needs.items()
    }
    return "neutral" if fold(event, granted, flags) else "failure"


def beside(state: State) -> frozenset[str]:
    if state.tier < Priority.PROMOTION or state.flags.mutation != "false":
        return frozenset()
    return MUTATION_JOBS & (state.gates.keys() | set(state.idle))


def deciding(state: State) -> list[str]:
    left = beside(state)
    held = {ref for gate, refs in state.gates.items() if gate not in left for ref in refs}
    dropped = {ref for gate in left for ref in state.gates.get(gate, ())}
    return [ref for ref in state.units if ref in held or ref not in dropped]


def verdict(state: State, needs: Mapping[str, Mapping[str, Any]], event: str, fold: Fold) -> str:
    left = beside(state)
    return concluded({gate: record for gate, record in needs.items() if gate not in left}, event, state.flags, fold)


def beside_line(state: State) -> str:
    names = ", ".join(sorted(gate for gate in beside(state) if state.gates.get(gate) or gate in state.idle))
    if not names:
        return UNGRADED if state.posts_gate else ""
    return (
        f"\nBeside this check, each with a check and a colour of its own: {names}."
        " Gate — Required neither needs nor reads them."
    )


def lines(state: State) -> str:
    return text(state.outputs.get(OUTPUT, {})) + whole_line(state) + beside_line(state)


def text(results: Mapping[str, str]) -> str:
    if not results:
        return ""
    rows = [f"{name}: {result}" for name, result in sorted(results.items()) if not name.startswith("_")]
    return "\nGitHub gate results " + results.get("_run", "(no matching run)") + ":\n" + "\n".join(rows)


def target(state: State, status: str, result: str | None) -> tuple[str, str | None]:
    if status != "completed" or state.superseded:
        return status, result
    for external in (state.outputs.get(OUTPUT), state.outputs.get(WHOLE)):
        read = conclusion(external) if external else "success"
        if read is None:
            return "in_progress", None
        if read != "success":
            return status, "failure"
    return status, result


def whole(grades: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    ranked: dict[int, dict[str, str]] = {}
    for grade in grades:
        if grade.get("class") != "promotion" or grade.get("lane") != "dev" or grade.get("error"):
            continue
        result = _whole_result(grade)
        if result in VERDICTS or not grade.get("superseded"):
            ranked.setdefault(WHOLE_RANKS.get(result, 2), {WHOLE: result, "_run": str(grade["run"])})
    return ranked[min(ranked)] if ranked else {WHOLE: "pending"}


def _whole_result(grade: Mapping[str, Any]) -> str:
    refused = grade.get("refused_checks", {}).get("required")
    posted = refused or grade.get("checks", {}).get("required", {})
    ended = bool(refused) or posted.get("status") == "completed"
    return str(posted.get("conclusion")) if ended else "pending"


def _refresh_whole(state: State, grades: Grades, now_ms: int) -> None:
    held = state.outputs.get(WHOLE)
    if held and held[WHOLE] == "pending" and ("_at" not in held or now_ms - int(held["_at"]) >= WHOLE_EVERY_MS):
        state.outputs[WHOLE] = {**whole(grades(state.promotion)), "_at": str(now_ms)}


def whole_line(state: State) -> str:
    held = state.outputs.get(WHOLE)
    if not held:
        return ""
    named = f"\nA condition of this gate, the lab's whole grade of {state.promotion}, "
    if "_run" not in held:
        return f"{named}is not there: the lab holds none yet, and this check stays open until one ends."
    return f"{named}{'still runs' if held[WHOLE] == 'pending' else f'ended {held[WHOLE]}'}: {held['_run']}."


def plan(original: Plan, workflows: Mapping[str, Any], git: Callable[..., str], grader: str, head: str) -> Plan:
    block = lab_block(git("show", f"{grader}:{DELIVERY}"))
    names = expected(workflows, authoritative_gates(block, Priority.PULL_REQUEST))
    needs = {OUTPUT: dict.fromkeys(names, "pending")} if names else {}
    if original.posts_gate and needs_whole_grade(git, head):
        needs[WHOLE] = {WHOLE: "pending"}
    return replace(original, outputs={**original.outputs, **needs}) if needs else original


def outputs(original: Plan, enabled: bool) -> dict[str, dict[str, str]]:
    return {job: dict(values) for job, values in original.outputs.items() if job != OUTPUT or enabled}


def refresh(
    state: State,
    reader: Callable[[str, str, tuple[str, ...]], dict[str, str] | None] | None,
    grades: Grades,
    now_ms: int,
) -> None:
    _refresh_whole(state, grades, now_ms)
    external = state.outputs.get(OUTPUT)
    if external and conclusion(external) is None and reader is not None:
        names = tuple(name for name in external if not name.startswith("_"))
        results = reader(state.repo.removeprefix("https://github.com/"), state.promotion or state.head, names)
        if results is not None:
            state.outputs[OUTPUT] = results


def _unserved_lint(state: State) -> bool:
    outcomes = {state.units[ref].outcome for ref in state.gates.get("lint", [])}
    return (
        state.posted.get("lint") == ["completed", "failure"] and UNSERVED in outcomes and outcomes <= {PASSED, UNSERVED}
    )


def matching(
    request: GradeRequest,
    run: str,
    latest: str | None,
    required: tuple[str, ...],
    grade: Callable[[str], State | None],
    enabled: bool,
) -> str | None:
    for candidate in dict.fromkeys((run, latest)):
        if candidate is None or not (candidate == run or candidate.startswith(f"{run}-")):
            continue
        state = grade(candidate)
        if (
            state is not None
            and not state.superseded
            and state.required == list(required)
            and not _unserved_lint(state)
        ):
            if enabled and (request.gate or request.promotion):
                if OUTPUT not in state.outputs or request.asked_ms > state.asked_ms:
                    continue
            return candidate
    return None


def _result(jobs: Sequence[Mapping[str, Any]], completed: bool) -> str:
    if not jobs:
        return "missing" if completed else "pending"
    if any(job.get("status") != "completed" for job in jobs):
        return "missing" if completed else "pending"
    values = [job.get("conclusion") for job in jobs]
    for bad in ("failure", "cancelled", "timed_out", "action_required", "neutral", None):
        if bad in values:
            return str(bad or "missing")
    if all(value == "skipped" for value in values):
        return "skipped"
    if any(job.get("conclusion") == "skipped" and " / " not in job["name"] for job in jobs):
        return "skipped"
    return "success" if all(value in ("success", "skipped") for value in values) else "failure"


def _logical(jobs: Sequence[Mapping[str, Any]], run: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    executor = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"
    if not any(
        row.get("path") == executor and row.get("ref") == "refs/heads/main"
        for row in run.get("referenced_workflows", ())
    ):
        return jobs
    calls: dict[str, dict[str, Mapping[str, Any]]] = {}
    invalid: set[str] = set()
    kept: list[Mapping[str, Any]] = []
    for job in jobs:
        parent, separator, part = job["name"].rpartition(" / ")
        if not separator or re.fullmatch(r"admission|execute(?:_[a-z]+)*", part) is None:
            kept.append(job)
            continue
        parts = calls.setdefault(parent, {})
        if part in parts:
            invalid.add(parent)
        parts[part] = job
    for parent, parts in calls.items():
        admission = parts.get("admission")
        executed = [job for part, job in parts.items() if part != "admission" and job.get("conclusion") != "skipped"]
        if parent in invalid or admission is None or len(executed) > 1:
            kept.append({"name": parent, "status": "completed", "conclusion": "failure"})
        elif admission.get("conclusion") != "success":
            kept.append({**admission, "name": parent})
        elif executed:
            kept.append({**executed[0], "name": parent})
        else:
            kept.append({"name": parent, "status": "queued", "conclusion": None})
    return kept


class Reader:
    def __init__(self, api: Callable[[str], API] = Actions) -> None:
        self.api = api
        self.clients: dict[str, API] = {}
        self.lock = Lock()

    def client(self, repo: str) -> API:
        with self.lock:
            if repo not in self.clients:
                self.clients[repo] = self.api(repo)
            return self.clients[repo]

    def __call__(self, repo: str, head: str, names: tuple[str, ...]) -> dict[str, str]:
        api = self.client(repo)
        runs: list[dict[str, Any]] = []
        for page in range(1, 11):
            listed = api.json(f"{RUNS}&page={page}")["workflow_runs"]
            runs = [
                run
                for run in listed
                if run.get("event") == "workflow_dispatch"
                and run.get("head_branch") == "dev"
                and graded_head(run) == head
            ]
            if runs or len(listed) < 100:
                break
        if not runs:
            return dict.fromkeys(names, "missing")
        run = max(runs, key=lambda row: row["id"])
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            listed = api.json(f"actions/runs/{run['id']}/jobs?filter=latest&per_page={JOBS_PAGE}&page={page}")["jobs"]
            jobs.extend(listed)
            if len(listed) < JOBS_PAGE:
                break
            page += 1
        logical = [{**job, "name": "sonar"} if job["name"] == "sonar hand off" else job for job in _logical(jobs, run)]
        results = {
            name: _result(
                [job for job in logical if job["name"] == name or job["name"].startswith((name + " (", name + " / "))],
                run["status"] == "completed",
            )
            for name in names
        }
        return {**results, "_run": str(run["html_url"])}


class Background:
    def __init__(self, reader: Reader | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.reader = reader or Reader()
        self.clock = clock
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.pending: dict[tuple[str, str, tuple[str, ...]], tuple[float, Future[dict[str, str]]]] = {}
        self.paused: dict[tuple[str, str, tuple[str, ...]], float] = {}

    def __call__(self, repo: str, head: str, names: tuple[str, ...]) -> dict[str, str] | None:
        key = (repo, head, names)
        now = self.clock()
        self.pending = {
            each: entry
            for each, entry in self.pending.items()
            if each == key or not entry[1].done() or now - entry[0] < 30
        }
        self.paused = {each: until for each, until in self.paused.items() if now < until}
        if key in self.paused:
            return None
        if key not in self.pending:
            if len(self.pending) < 64:
                self.pending[key] = (now, self.pool.submit(self.reader, repo, head, names))
            return None
        started, future = self.pending[key]
        if not future.done():
            return None
        try:
            results = future.result()
        except (FetchRefused, OSError, ValueError, KeyError) as error:
            del self.pending[key]
            self.paused[key] = now + PAUSE_S
            print(f"the read of the gate run of {head} raised {error!r}; it is read again in {PAUSE_S:g} s", flush=True)
            return None
        if conclusion(results) is not None or now - started >= 30:
            del self.pending[key]
        return results
