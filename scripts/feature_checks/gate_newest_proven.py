"""Live check that the waiting place of the release gate stays with the newest proven commit, that no job of the gate
reads the sent commit before admission took it, that a start refused for moved workflow files is tried again or ends
red, and that a gate CI did not start ends in admission without taking that place. The installed start is played
against a made up GitHub, and the workflow is read from this checkout."""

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
SENT = re.compile(r"\binputs\.head\b")
STATUS_FUNCTION = re.compile(r"\b(?:always|cancelled|failure)\(\)")
SUCCEEDED = re.compile(r"needs\.([\w-]+)\.result == 'success'")
NOT_THE_GATE = re.compile(r"github\.event_name (?:== '(?!workflow_dispatch')\w+'|!= 'workflow_dispatch')")


def _start(
    head: str, green: set[str], gates: tuple[str, ...] = (), rounds: tuple[str, ...] = (), moved: bool = False
) -> str:
    """What the installed start does for the head: the head it sends to a new gate run, or that it waits or ends red.
    The gates are the commits of the unfinished gate runs, and the rounds are the unfinished pushes, newest first."""
    from scripts import ci_gate_dispatch

    def api(path: str) -> Any:
        if "/check-runs?" in path:
            passed = path.split("/commits/")[1].split("/")[0] in green
            return {"check_runs": [{"conclusion": "success" if passed else "failure"}]}
        if "/dev-push.yml/" in path:
            listed = [(TIP, "completed"), *((commit, "in_progress") for commit in rounds), (head, "completed")]
            runs = [{"head_sha": sha, "status": status} for sha, status in listed]
            return {"workflow_runs": [{**run, "run_number": len(runs) - at} for at, run in enumerate(runs)]}
        if "/test.yml/" in path:
            waiting = {"status": "pending", "conclusion": None, "head_sha": TIP}
            titles = [f"Tests of {gate} since {PROMOTED}" for gate in gates]
            return {"workflow_runs": [{**waiting, "display_title": title} for title in titles]}
        if "/compare/" in path:
            base, other = path.split("/compare/")[1].split("?")[0].split("...")
            return {"status": "ahead" if HISTORY.index(other) > HISTORY.index(base) else "behind"}
        if "/git/trees/" in path:
            return {"tree": [{"path": ".github", "sha": path if moved else "same"}]}
        return {"sha": TIP, "commit": {"message": f"Graded dev revision: {PROMOTED}"}}

    run = Mock(return_value="")
    with (
        patch.object(ci_gate_dispatch, "_api", api),
        patch.object(ci_gate_dispatch, "_run", run),
        patch.object(ci_gate_dispatch, "contains", Mock(return_value=True)),
    ):
        try:
            ci_gate_dispatch.start("o/r", head)
        except SystemExit:
            return RED
    return str(run.call_args.args[-1]).removeprefix("head=") if run.called else WAITS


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


def _stopped(jobs: dict[str, dict[str, Any]]) -> set[str]:
    """The jobs that cannot run once admission refused: one without a status function needs all its needs."""
    from scripts.ci_wiring import needs_of

    stopped, before = {"admission"}, 0
    while len(stopped) > before:
        before = len(stopped)
        for name, job in jobs.items():
            condition = str(job.get("if", "")).removeprefix("${{").removesuffix("}}").strip()
            held = not STATUS_FUNCTION.search(condition) and bool(needs_of(job) & stopped)
            if held or _never(condition, stopped):
                stopped.add(name)
    return stopped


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
    ended, said = _admitted(jobs, "tcc-main-ci[bot]")
    return bool(readers) and readers <= _stopped(jobs) and ended == 1 and BY_HAND not in said


def _admitted(jobs: dict[str, dict[str, Any]], actor: str) -> tuple[int, str]:
    """How admission ends a run on dev that the actor started without naming a commit, and what it says."""
    run = {"GITHUB_REF": "refs/heads/dev", "GITHUB_SHA": TIP, "GATE_PLANT": "true", "GATE_BASE": PROMOTED}
    admit = str(jobs["admission"]["steps"][-1]["run"])
    env = {**os.environ, **run, "GATE_HEAD": "", "GITHUB_ACTOR": actor}
    ended = subprocess.run(["bash", "-e", "-c", admit], env=env, capture_output=True, text=True, timeout=5)
    return ended.returncode, ended.stdout


def _by_hand_refused(root: Path) -> bool:
    """Whether a gate that CI did not start keeps out of the waiting place and ends in admission with the reason, and
    a later attempt of a gate of CI replaces no waiting run."""
    from scripts.ci_branch_lanes import STARTED_GATE_CONCURRENCY

    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    ended, said = _admitted(workflow["jobs"], "nestorcolt")
    group = STARTED_GATE_CONCURRENCY["group"].replace("hosted-lane", "tests-dispatch-lane")
    return ended == 1 and BY_HAND in said and workflow["concurrency"] == {**STARTED_GATE_CONCURRENCY, "group": group}


def kept(root: Path = ROOT) -> bool:
    """Whether all repairs of the waiting gate hold in the installed start and the workflow at the root."""
    return _newest_waits() and _refused_start_is_told() and _admission_first(root) and _by_hand_refused(root)
