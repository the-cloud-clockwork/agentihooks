"""The reviewer of a quick swarm's completion round: a headless read only session on the harness of the master, which
gets the text of the task-completion-reviewer agent, the list and the last report, and nothing of the master's seat."""

import json
import shlex
import subprocess
import sys
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

import jsonschema

from hooks.context import worker_mode
from hooks.context.profile_chain import BUILT_IN_PROFILES, PACKAGE_ROLES
from scripts.headless import profile_run, runner, tiers
from scripts.quick import paths, registry
from scripts.quick.completion import Judge, Row
from scripts.quick.launch import SWARM_KEYS
from scripts.quick.layout import MASTER
from scripts.quick.member import DIR_ENV, QUICK_ENV, SEAT_ENV

AGENT = BUILT_IN_PROFILES / "package" / "agents" / "task-completion-reviewer.md"
SHELL_GUARD = PACKAGE_ROLES / "reviewer" / ".claude" / "conditions" / "pre-bash-no_shell_writes.py"
TIER, EFFORT = "low", "medium"
TIMEOUT_S = 1500.0
FETCH_S = 60
SEATED = (*SWARM_KEYS, QUICK_ENV, SEAT_ENV, DIR_ENV, "HERDR_PANE_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE")
FIELDS: dict[str, Any] = {
    "task": {"type": "string"},
    "state": {"type": "string", "enum": ["not done", "half done", "done", "proven", "not checked"]},
    "saw": {"type": "string"},
    "missing": {"type": "string"},
    "who": {"type": "string"},
    "moved": {"type": "boolean"},
}
ENTRY: dict[str, Any] = {
    "type": "object",
    "properties": FIELDS,
    "required": list(FIELDS),
    "additionalProperties": False,
}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"tasks": {"type": "array", "items": ENTRY}},
    "required": ["tasks"],
    "additionalProperties": False,
}
ASK = """{agent}

## This round

You run as a session of your own, for a quick swarm. The repository was fetched just now, so fetch nothing.

- repo: {directory}
- list, one address or task per line:

{listed}

- your last report, empty on the first round:

{before}

Answer with the JSON the schema asks for, one entry per task, in place of the lines above: `task`, `state`, `saw` what
you saw yourself, `missing` what is missing, `who` works on it now or `nobody`, and `moved`. Give a task of the last
report the same name again, letter by letter, as long as it stands under the list; repeat a `proven` one without a new
check. `moved` is true only when you see something new for the task since the last report: a commit, a branch, a pull
request, a release, or a part that was missing and is there now. Other words for the same gap are no move.
"""


def _asked(swarm: registry.Swarm, listed: str, before: list[Row]) -> str:
    agent = AGENT.read_text().split("---", 2)[2].strip()
    return ASK.format(agent=agent, directory=swarm.directory, listed=listed, before=json.dumps(before, indent=2))


def _claude(run: profile_run.ProfileRun, model: str) -> list[str]:
    guard = {"type": "command", "command": shlex.join([sys.executable, str(SHELL_GUARD)])}
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [guard]}]}}
    return [
        *profile_run.claude_args(run),
        *("--model", model, "--effort", EFFORT, "--strict-mcp-config"),
        *("--tools", "Read,Grep,Glob,Bash", "--settings", json.dumps(settings)),
    ]


def _codex(run: profile_run.ProfileRun, model: str) -> list[str]:
    """Codex keeps its writes in the run and temp folders with its own sandbox; its read only one closes the network,
    which the reviewer needs for the forge."""
    command, *rest = profile_run.codex_args(run)
    return [
        *(command, "--model", model, "--sandbox", "workspace-write", "--cd", str(run.run_dir)),
        *("-c", "sandbox_workspace_write.network_access=true", "-c", f'model_reasoning_effort="{EFFORT}"'),
        *rest,
    ]


def _fetch(directory: str) -> None:
    command = ["git", "-C", directory, "fetch", "--quiet", "origin"]
    with suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(command, capture_output=True, check=False, timeout=FETCH_S)


def _run(run: profile_run.ProfileRun, environ: Mapping[str, str]) -> object:
    model = tiers.model(run.harness, run.tier, environ)
    arguments = _claude(run, model) if run.harness == "claude" else _codex(run, model)
    env = {key: value for key, value in environ.items() if key not in SEATED} | {worker_mode.FLAG: "1"}
    code = profile_run.execute(["agentihooks", run.harness, *arguments], env, run.run_dir, run.timeout)
    if code != 0:
        return ""
    text = (run.run_dir / profile_run.TRANSCRIPT).read_text()
    found = profile_run.claude_result(text) if run.harness == "claude" else profile_run.codex_result(run, text)
    return found[0]


def judge(folder: Path, environ: Mapping[str, str]) -> Judge:
    """The reviewer session of one quick folder; it answers None when it failed, ran out of time or gave no verdict."""

    def ask(swarm: registry.Swarm, listed: str, before: list[Row]) -> list[Row] | None:
        work = paths.completion(folder) / "run"
        work.mkdir(parents=True, exist_ok=True)
        (work / profile_run.CODEX_LAST_MESSAGE).unlink(missing_ok=True)
        (work / profile_run.CODEX_OUTPUT_SCHEMA).write_text(json.dumps(SCHEMA))
        master = swarm.seat(MASTER)
        harness = "codex" if master and master.harness == "codex" else "claude"
        _fetch(swarm.directory)
        try:
            asked = _asked(swarm, listed, before)
            run = profile_run.ProfileRun("", harness, asked, SCHEMA, TIER, EFFORT, TIMEOUT_S, work)
            answer = _run(run, environ)
            verdict: dict[str, Any] = runner.validated(answer, SCHEMA)  # pyright: ignore[reportUnknownMemberType]
        except (OSError, ValueError, jsonschema.ValidationError):
            return None
        return verdict["tasks"]

    return ask
