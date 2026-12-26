"""Live check that the waiting place of the release gate stays with the newest proven commit, that no job of the gate
reads the sent commit before admission took it, that a commit reserved at its push gets its gate after dev moved its
workflow files, that a start refused for moved files is tried again or ends red, that a first attempt runs no job, and
that admission ends a gate CI did not start or run again. The installed start is played against a made up GitHub, and
the workflow is read from this checkout."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
PROMOTED, OLDER, NEWER, TIP = HISTORY = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
WAITS, RED = "waits", "red"
BY_HAND = "Only CI starts a gate on dev"
CI, HAND = "tcc-main-ci[bot]", "nestorcolt"
SENT = re.compile(r"\binputs\.head\b")
STATUS_FUNCTION = re.compile(r"\b(?:always|cancelled|failure)\(\)")
SUCCEEDED = re.compile(r"needs\.([\w-]+)\.result == 'success'")
NOT_THE_GATE = re.compile(r"github\.event_name (?:== '(?!workflow_dispatch')\w+'|!= 'workflow_dispatch')")


def _gate_run(number: int, head: str, commit: str, **given: Any) -> dict[str, Any]:
    """A gate run of the head on the commit as GitHub lists it: an ended reservation unless it is given otherwise."""
    title = f"Tests of {head} since {PROMOTED}"
    reserved = {"run_attempt": 1, "status": "completed", "conclusion": "skipped", "actor": {"login": CI}}
    return {"id": number, "head_sha": commit, "display_title": title, **reserved, **given}


def _start(
    head: str,
    green: set[str],
    gates: tuple[str, ...] = (),
    rounds: tuple[str, ...] = (),
    moved: bool = False,
    held_on: str = "",
) -> str:
    """What the installed start does for the head: the head of the gate run it starts, or that it waits or ends red. The
    gates are the commits of the unfinished gate runs, the rounds are the unfinished pushes, newest first, and a head
    held on a commit has its gate run reserved there."""
    from scripts import ci_gate_dispatch

    started: list[str] = []
    listed = [
        _gate_run(place, gate, TIP, run_attempt=2, status="pending", conclusion=None)
        for place, gate in enumerate(gates)
    ]
    if held_on:
        listed.append(_gate_run(len(listed), head, held_on))

    def api(path: str) -> Any:
        if "/check-runs?" in path:
            passed = path.split("/commits/")[1].split("/")[0] in green
            return {"check_runs": [{"conclusion": "success" if passed else "failure"}]}
        if "/dev-push.yml/" in path:
            pushes = [(TIP, "completed"), *((commit, "in_progress") for commit in rounds), (head, "completed")]
            runs = [{"head_sha": sha, "status": status} for sha, status in pushes]
            return {"workflow_runs": [{**run, "run_number": len(runs) - at} for at, run in enumerate(runs)]}
        if "/test.yml/" in path:
            return {"workflow_runs": listed}
        if "/compare/" in path:
            base, other = path.split("/compare/")[1].split("?")[0].split("...")
            return {"status": "ahead" if HISTORY.index(other) > HISTORY.index(base) else "behind"}
        if "/git/trees/" in path:
            return {"tree": [{"path": ".github", "sha": path if moved else "same"}]}
        return {"sha": TIP, "commit": {"message": f"Graded dev revision: {PROMOTED}"}}

    def run(*command: str) -> str:
        if command[-1].endswith("/rerun"):
            again = int(command[-1].split("/")[-2])
            started.extend(ci_gate_dispatch.graded_head(run) for run in listed if run["id"] == again)
        elif command[-1].startswith("head="):
            listed.insert(0, _gate_run(len(listed), command[-1].removeprefix("head="), TIP))
        return ""

    with (
        patch.object(ci_gate_dispatch, "_api", api),
        patch.object(ci_gate_dispatch, "_run", run),
        patch.object(ci_gate_dispatch, "contains", Mock(return_value=True)),
    ):
        try:
            ci_gate_dispatch.start("o/r", head)
        except SystemExit:
            return RED
    return started[0] if started else WAITS


def _newest_waits() -> bool:
    """Whether an older start leaves the place of a newer proven gate alone, while a newer commit takes the place of an
    older one and an unproven gate holds no proven commit back."""
    both = {OLDER, NEWER}
    kept = _start(OLDER, both, gates=(PROMOTED, NEWER)) == WAITS
    return kept and _start(NEWER, both, gates=(OLDER,)) == NEWER and _start(OLDER, {OLDER}, gates=(NEWER,)) == OLDER


def _refused_start_is_told() -> bool:
    """Whether a start refused for moved workflow files waits on a newer round, and ends red when none is left."""
    again = _start(OLDER, {OLDER}, rounds=(NEWER,), moved=True) == WAITS
    return again and _start(OLDER, {OLDER}, moved=True) == RED


def _reserved_start_holds() -> bool:
    """Whether a head reserved on its own workflow files gets its gate after dev moved them, unless a newer proven gate
    is unfinished, while one reserved on other files gets none."""
    started = _start(OLDER, {OLDER}, moved=True, held_on=OLDER) == OLDER
    gives_way = _start(OLDER, {OLDER, NEWER}, gates=(NEWER,), moved=True, held_on=OLDER) == WAITS
    return started and gives_way and _start(OLDER, {OLDER}, moved=True, held_on=TIP) == RED


def _split(condition: str, mark: str) -> list[str]:
    """The parts of a condition that the mark joins outside every bracket."""
    parts, depth, begun = list[str](), 0, 0
    for at, sign in enumerate(condition):
        depth += (sign == "(") - (sign == ")")
        if depth == 0 and condition.startswith(mark, at):
            parts.append(condition[begun:at].strip())
            begun = at + len(mark)
    return [*parts, condition[begun:].strip()]


def _never(condition: str, stopped: set[str]) -> bool:
    """Whether the condition cannot hold in a gate run where the stopped jobs did not succeed; a term this does not
    read counts as one that can hold."""
    if len(either := _split(condition, "||")) > 1:
        return all(_never(part, stopped) for part in either)
    if len(both := _split(condition, "&&")) > 1:
        return any(_never(part, stopped) for part in both)
    if condition.startswith("(") and condition.endswith(")"):
        return _never(condition[1:-1].strip(), stopped)
    needed = SUCCEEDED.fullmatch(condition)
    return needed[1] in stopped if needed else NOT_THE_GATE.fullmatch(condition) is not None


def _stopped(jobs: dict[str, dict[str, Any]], ended: set[str]) -> set[str]:
    """The jobs that cannot run once the ended ones did not succeed: one without a status function needs all its
    needs."""
    from scripts.ci_wiring import needs_of

    stopped, before = set(ended), 0
    while len(stopped) > before:
        before = len(stopped)
        for name, job in jobs.items():
            condition = _condition(job)
            held = not STATUS_FUNCTION.search(condition) and bool(needs_of(job) & stopped)
            if held or _never(condition, stopped):
                stopped.add(name)
    return stopped


def _condition(job: dict[str, Any]) -> str:
    return str(job.get("if", "")).removeprefix("${{").removesuffix("}}").strip()


def _first_attempt_only_reserves(root: Path) -> bool:
    """Whether the first attempt of a gate run on dev runs no job and has a group of its own, so one gate runs at a time
    and only a rerun CI triggered replaces the waiting one."""
    from scripts.ci_branch_lanes import RESERVED_GATE_CONCURRENCY, with_dispatch_lanes
    from scripts.ci_gate_queue import FIRST_ATTEMPT

    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    jobs: dict[str, dict[str, Any]] = workflow["jobs"]
    skipped = {name for name, job in jobs.items() if FIRST_ATTEMPT in _split(_condition(job), "&&")}
    reserved = with_dispatch_lanes(RESERVED_GATE_CONCURRENCY)
    return workflow["concurrency"] == reserved and _stopped(jobs, skipped) == set(jobs)


def _admission_first(root: Path) -> bool:
    """Whether every job of the gate that reads the sent commit is stopped by a refused admission, and admission
    refuses a run on dev that names no commit."""
    workflows = root / ".github/workflows"
    jobs: dict[str, dict[str, Any]] = yaml.safe_load((workflows / "test.yml").read_text())["jobs"]

    def reads(job: dict[str, Any]) -> bool:
        called = str(job.get("uses", ""))
        inner = (workflows / called.rsplit("/", 1)[1]).read_text() if called.startswith("./") else ""
        return SENT.search(json.dumps(job) + inner) is not None

    readers = {name for name, job in jobs.items() if reads(job)}
    ended, said = _admitted(jobs, CI, CI)
    return bool(readers) and readers <= _stopped(jobs, {"admission"}) and ended == 1 and BY_HAND not in said


def _admitted(
    jobs: dict[str, dict[str, Any]], actor: str, again: str, head: str = "", files: str = ""
) -> tuple[int, str]:
    """How admission ends a run on dev that the first login started and the second runs again, and what it says. The run
    names no commit, or an older one whose workflow files GitHub answers with."""
    run = {"GITHUB_REF": "refs/heads/dev", "GITHUB_SHA": TIP, "GATE_PLANT": "true", "GATE_BASE": PROMOTED}
    logins = {"GITHUB_ACTOR": actor, "GITHUB_TRIGGERING_ACTOR": again, "GITHUB_REPOSITORY": "o/r"}
    answers = f'gh() {{ case "$2" in */compare/*) echo ahead;; */trees/{TIP}) echo own;; *) echo "{files}";; esac; }}\n'
    admit = answers + str(jobs["admission"]["steps"][-1]["run"])
    env = {**os.environ, **run, **logins, "GATE_HEAD": head}
    ended = subprocess.run(["bash", "-e", "-c", admit], env=env, capture_output=True, text=True, timeout=5)
    return ended.returncode, ended.stdout


def _admission_holds(root: Path) -> bool:
    """Whether admission ends a gate that CI did not start, or that CI did not run again, with the reason, and takes a
    commit only with the workflow files of its run."""
    jobs = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]
    by_hand = (_admitted(jobs, *logins, OLDER, "own") for logins in ((HAND, HAND), (HAND, CI), (CI, HAND)))
    refused = all(ended == 1 and BY_HAND in said for ended, said in by_hand)
    taken, moved = (_admitted(jobs, CI, CI, OLDER, files)[0] for files in ("own", "other"))
    return refused and taken == 0 and moved == 1


def kept(root: Path = ROOT) -> bool:
    """Whether all repairs of the waiting gate hold in the installed start and the workflow at the root."""
    starts = _newest_waits() and _refused_start_is_told() and _reserved_start_holds()
    return starts and _admission_first(root) and _admission_holds(root) and _first_attempt_only_reserves(root)
