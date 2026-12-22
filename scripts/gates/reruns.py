"""The CI rerun budget: at most two reruns per pull request head; a rerun of jobs cancelled before a runner took them is free."""

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.gates import log
from scripts.gates.base import Call, Decision, Who
from scripts.gates.budget import Budget
from scripts.gates.identity import program_index, simple_commands
from scripts.gates.verdicts import Verdicts

PASSED = frozenset({"success", "skipped", "neutral"})
VALUE_FLAGS = {"-j": "job", "--job": "job", "-R": "repo", "--repo": "repo"}
GH_TIMEOUT_SEC = 8
JOB_PAGE = 100
RERUN_CAP = 2
REST_RERUN = re.compile(
    r"(?:^|/)repos/(?P<repo>[^/]+/[^/]+)/actions/(?:runs/(?P<run>\d+)/rerun(?:-failed-jobs)?|jobs/(?P<job>\d+)/rerun)$"
)


@dataclass(frozen=True)
class Target:
    run: str = ""
    job: str = ""
    repo: str = ""


def _target(args):
    found, words = {"run": "", "job": "", "repo": ""}, iter(args)
    for word in words:
        flag, eq, value = word.partition("=")
        if flag in VALUE_FLAGS:
            found[VALUE_FLAGS[flag]] = value if eq else next(words, "")
        elif not (found["run"] or flag.startswith("-")):
            found["run"] = flag
    return Target(**found)


def _rest_target(args):
    for word in args:
        found = REST_RERUN.search(word)
        if found:
            return Target(run=found["run"] or "", job=found["job"] or "", repo=found["repo"])
    return None


def targets(command):
    for words in simple_commands(command):
        index = program_index(words)
        if index is None or PurePosixPath(words[index]).name != "gh":
            continue
        if words[index + 1 : index + 3] == ["run", "rerun"]:
            yield _target(words[index + 3 :])
        elif words[index + 1 : index + 2] == ["api"]:
            found = _rest_target(words[index + 2 :])
            if found:
                yield found


def _api(path, run):
    out = run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=GH_TIMEOUT_SEC)
    return json.loads(out.stdout)


def gh_jobs(target: Target, run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    repo = target.repo or "{owner}/{repo}"
    if target.job:
        return [_api(f"repos/{repo}/actions/jobs/{target.job}", run)]
    if target.run:
        path = f"repos/{repo}/actions/runs/{target.run}/jobs?per_page={JOB_PAGE}"
        listed = _api(path, run)["jobs"]
        jobs: list[dict[str, Any]] = [*listed]
        while len(listed) == JOB_PAGE:
            listed = _api(f"{path}&page={len(jobs) // JOB_PAGE + 1}", run)["jobs"]
            jobs += listed
        return jobs
    return []


def exempt(jobs):
    unsuccessful = [job for job in jobs if job.get("conclusion") not in PASSED]
    return bool(unsuccessful) and all(
        job.get("conclusion") == "cancelled" and not job.get("runner_name") for job in unsuccessful
    )


def refusal(slug, head, cap):
    return (
        f"CI reruns on pull request head {head[:12]} are spent: {cap} of {cap}. Read the failed job's log and push "
        f'a fix, or block with agentihooks swarm {slug} block "<why>"'
    )


class RerunBudget:
    name = "reruns"
    default_mode = "enforce"

    def __init__(self, cap=RERUN_CAP, jobs=gh_jobs):
        self.cap, self.jobs = cap, jobs

    def matches(self, call):
        return call.tool == "Bash" and "gh" in call.command and "rerun" in call.command

    def decide(self, call: Call, who: Who, state: Verdicts) -> Decision:
        if not who.pinned:
            return Decision()
        for target in targets(call.command):
            found = self.jobs(target) if target.run or target.job else []
            if not found or exempt(found):
                continue
            head = found[0]["head_sha"]
            allowed, spent = Budget(state.slug, self.name, state.home).spend(head, "reruns", self.cap, call.tool_use_id)
            if not allowed:
                return Decision.deny(refusal(who.swarm, head, self.cap))
            reason = f"CI reruns {spent} of {self.cap} on head {head[:12]}"
            log.append(state.slug, log.Row.of(self.name, "count", who, call.tool, reason), state.home)
        return Decision()


def released(payload: dict[str, Any], home: Path | None = None) -> None:
    """Give back the CI reruns counted for a call the PreToolUse hook denied, since a denied call never runs."""
    call = Call.from_payload(payload)
    if RerunBudget().matches(call):
        Budget(Who.from_env().swarm, RerunBudget.name, home).refund(call.tool_use_id)
