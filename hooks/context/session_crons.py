"""The file of the session crons an agent process holds. The harness keeps its own timers in memory only and writes no
file, so each CronCreate, CronList and CronDelete call is recorded here as it returns, under the agent process the
timers live and die with. A file of another process that took the same number later is read as empty."""

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from scripts.aicode_tokens import atomic_write

TOOLS = ("CronCreate", "CronList", "CronDelete")
KEPT_S = 30 * 86400
TASK = re.compile(r"^Scheduled (?:recurring|one-shot) task ([0-9A-Za-z_-]+)")
PROC = Path("/proc")
Job = dict[str, Any]


def _words(text: object) -> str:
    return " ".join(str(text or "").split())


def _agent() -> int:
    from hooks.context.account_sessions import agent_pid

    return agent_pid()


def _born(pid: int) -> str:
    """The start time of the process as the kernel counts it; empty where it cannot be read."""
    try:
        return (PROC / str(pid) / "stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""


def path(pid: int | None = None) -> Path:
    """The file of the session crons of an agent process, this one by default."""
    from hooks import config

    given = os.environ.get("AGENTIHOOKS_HOME")
    home = Path(given) if given else config.AGENTIHOOKS_HOME
    return home / "session_crons" / f"agent-{_agent() if pid is None else pid}.json"


def jobs(now: float | None = None) -> dict[str, Job]:
    """The session crons this agent process holds, by job id; one the harness has expired is left out."""
    pid = _agent()
    try:
        kept: object = json.loads(path(pid).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(kept, dict) or cast(dict[str, object], kept).get("born") != _born(pid):
        return {}
    found: object = cast(dict[str, object], kept).get("jobs")
    at = time.time() if now is None else now
    return {
        str(job_id): cast(Job, job)
        for job_id, job in (cast(dict[object, object], found).items() if isinstance(found, dict) else ())
        if isinstance(job, dict) and at - _since(cast(Job, job)) < KEPT_S
    }


def _since(job: Job) -> float:
    """When the job was recorded; one whose time cannot be read counts as expired."""
    try:
        return float(job.get("at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _save(kept: dict[str, Job]) -> bool:
    pid = _agent()
    target = path(pid)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, json.dumps({"born": _born(pid), "jobs": kept}).encode(), 0o600)
    except OSError:
        return False
    return True


def _answer(response: object) -> dict[str, Any]:
    """The tool's answer as named fields: given as such, as their JSON text, or as the sentence that names the job."""
    if isinstance(response, dict):
        return cast(dict[str, Any], response)
    text = str(response or "")
    try:
        parsed: object = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return cast(dict[str, Any], parsed)
    named = TASK.search(text)
    return {"id": named.group(1)} if named else {}


def _listed(kept: dict[str, Job], listed: list[object], now: float) -> dict[str, Job]:
    found: dict[str, Job] = {}
    for entry in listed:
        if not isinstance(entry, dict) or not cast(Job, entry).get("id"):
            continue
        job = cast(Job, entry)
        known = kept.get(str(job["id"]), {})
        found[str(job["id"])] = {
            "cron": str(job.get("cron") or ""),
            "prompt": _words(job.get("prompt")),
            "recurring": known.get("recurring", job.get("recurring") is not False),
            "at": known.get("at", now),
        }
    return found


def record(payload: Mapping[str, Any], now: float | None = None) -> bool:
    """Keep what a returned session cron call changed: a job created, a job deleted, or the whole list as listed."""
    name, given, at = payload.get("tool_name"), payload.get("tool_input"), time.time() if now is None else now
    if name not in TOOLS:
        return False
    fields = cast(dict[str, Any], given) if isinstance(given, dict) else {}
    answer = _answer(payload.get("tool_response"))
    kept = jobs(at)
    if name == "CronDelete":
        kept.pop(str(fields.get("id") or answer.get("id") or ""), None)
    elif name == "CronList":
        if not isinstance(answer.get("jobs"), list):
            return False
        kept = _listed(kept, cast(list[object], answer["jobs"]), at)
    elif answer.get("id"):
        kept[str(answer["id"])] = {
            "cron": str(fields.get("cron") or ""),
            "prompt": _words(fields.get("prompt")),
            "recurring": fields.get("recurring") is not False,
            "at": at,
        }
    else:
        return False
    return _save(kept)


def held(match: Callable[[Mapping[str, object]], bool], now: float | None = None) -> bool:
    """Whether this agent process holds a session cron that ``match`` names."""
    return any(match(job) for job in jobs(now).values())


def forget(payload: Mapping[str, Any]) -> None:
    """Drop the file when the session ends; a clear keeps the process and so its session crons."""
    if payload.get("reason") == "clear":
        return
    try:
        path().unlink(missing_ok=True)
    except OSError:
        return
