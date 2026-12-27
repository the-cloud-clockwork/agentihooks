from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable, Mapping

from hooks import common
from hooks.context.account_sessions import (
    CODEX_DEFAULT,
    CODEX_TOKEN_PREFIX,
    TOKEN_PREFIX,
    UNROUTED,
    account_from_names,
    agent_command,
    codex_account_from_names,
    environment_account,
    route_kind,
    started_by,
)
from scripts import pane_restore
from scripts.claude_config import ROUTE_FOLDER, login_slot, outside_login
from scripts.herdr_setup import resume_off

SOURCE = "agentihooks"
TIMEOUT_S = 3.0
FAILED = "herdr resume report failed"
NO_COMMAND = "unknown option: --"
UNDETECTED = "resume_not_accepted"
COMMAND_SINCE = (0, 9, 2)
RETRY_S = 0.5
TRIES = 20
HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
TOKENS = {"claude": TOKEN_PREFIX, "codex": CODEX_TOKEN_PREFIX}
RESUME = {"claude": ["--resume"], "codex": ["resume"]}
LAUNCHER = "AGENTIHOOKS_RESUME_LAUNCHER"
HELD = "AGENTIHOOKS_PANE_HELD"
ECHO = "echo"
STORED_LOGIN = "agentihooks opens no agent here: this pane ran on a stored claude ai login of the masters, conversation"


log: Callable[[str, dict[str, str]], None] = getattr(common, "log")


def login_route(environ: Mapping[str, str]) -> str:
    """The route of a session on an API key or an interactive login, read before any token: the hook process loads the
    env files, so it can hold a pool token of the same name."""
    kind = route_kind([name for name, value in environ.items() if value])
    return "" if kind == "subscription" else kind


def routed(environ: Mapping[str, str], target: str) -> bool:
    if login_route(environ):
        return True
    if target == "codex":
        return codex_account_from_names(name for name, value in environ.items() if value) != CODEX_DEFAULT
    return environment_account(environ) != UNROUTED


def resume_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str] | None:
    if not session_id or environ.get("HERDR_ENV") != "1" or not environ.get("HERDR_PANE_ID"):
        return None
    if not environ.get("HERDR_BIN_PATH") or resume_off(environ) or target not in HOMES:
        return None
    argv = chosen_argv(environ, session_id, target)
    return None if argv is None or any("'" in arg for arg in argv) else argv


def started_by_pane_shell(environ: Mapping[str, str]) -> bool:
    """Whether the pane shell named in this environment started the agent that ran this hook."""
    shell = pane_restore.shell_pid(environ)
    return bool(shell) and started_by(shell)


def holds_pane(environ: Mapping[str, str]) -> bool:
    """Whether the agent of this session is the program the pane shell started. A session another agent started in
    the same pane, a one shot run of a tool or a background session, carries the pane's environment and is not it.
    The hook settles the answer and hands it on in HELD, because the reporter runs detached from the agent."""
    settled = environ.get(HELD)
    return settled == "1" if settled in ("0", "1") else started_by_pane_shell(environ)


def chosen_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str] | None:
    """A session a typed command started in a pane whose shell records its commands comes back through pane restore;
    a swarm, a named launcher and every other pane keep the command stored for them. The command names the address
    the journal is kept under, so it still finds the journal after herdr gave a moved pane another address. A
    session that is not the pane's own agent reports nothing, so herdr keeps what the pane's agent reported."""
    if environ.get("AGENTIHOOKS_SWARM") or environ.get(LAUNCHER, "").split() or not pane_restore.typed_pane(environ):
        return stored_argv(environ, session_id, target)
    if not holds_pane(environ):
        return None
    restore = ["agentihooks", "pane", "restore", "--agent", target, "--conversation", session_id]
    return [*restore, "--pane", environ["HERDR_PANE_ID"]]


def stored_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str] | None:
    swarm = environ.get("AGENTIHOOKS_SWARM")
    if swarm:
        return [ECHO, "agentihooks", "swarm", swarm, "reopens", environ.get("AGENTIHOOKS_AGENT_NAME") or session_id]
    launcher = environ.get(LAUNCHER, "").split()
    if launcher:
        return [*launcher, *RESUME[target], session_id]
    if routed(environ, target):
        return routed_argv(environ, session_id, target)
    return None


def routed_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str]:
    if target == "claude" and login_route(environ) == "interactive" and outside_login(environ) != environ:
        slot = login_slot(environ)
        if slot:
            return ["agentihooks", target, "--route", ROUTE_FOLDER, "--slot", str(slot), *RESUME[target], session_id]
        return [ECHO, *STORED_LOGIN.split(), session_id]
    home = environ.get(HOMES[target])
    prefix = ["env", f"{HOMES[target]}={home}"] if home else []
    return [*prefix, "agentihooks", target, *own_route(environ, target), *RESUME[target], session_id]


def own_route(environ: Mapping[str, str], target: str) -> list[str]:
    names = [name for name, value in environ.items() if value]
    return ["--route", login_route(environ) or account_from_names(names, TOKENS[target])]


def report(
    payload: Mapping[str, object],
    environ: Mapping[str, str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Tell herdr how to reopen this pane; a herdr before 0.9.2 takes no command, so it gets the session id."""
    active = os.environ if environ is None else environ
    command = report_command(payload, active)
    if command is None:
        return False
    refused = offer(payload, active, run, sleep)
    if refused is None and drops_command(active, run):
        refused = NO_COMMAND
    if refused is not None and refused.startswith(NO_COMMAND) and command[command.index("--") + 1] != ECHO:
        refused = refusal(session_command(payload, active), run)
    if refused is not None:
        log(FAILED, {"error": refused})
    return refused is None


def offer(
    payload: Mapping[str, object],
    environ: Mapping[str, str],
    run: Callable[..., subprocess.CompletedProcess[str]],
    sleep: Callable[[float], None],
) -> str | None:
    """Offer the command until herdr has detected the agent: before that it answers resume_not_accepted."""
    refused = None
    for attempt in range(TRIES):
        if attempt:
            sleep(RETRY_S)
        refused = refusal(report_command(payload, environ) or [], run)
        if refused is None or UNDETECTED not in refused:
            break
    return refused


def drops_command(environ: Mapping[str, str], run: Callable[..., subprocess.CompletedProcess[str]]) -> bool:
    """A server older than its client answers ok to a resume command and keeps nothing."""
    command = [environ["HERDR_BIN_PATH"], "status", "server", "--json"]
    try:
        done = run(command, capture_output=True, text=True, timeout=TIMEOUT_S)
        version = tuple(int(part) for part in json.loads(done.stdout)["version"].split("."))
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return False
    return version < COMMAND_SINCE


def refusal(command: list[str], run: Callable[..., subprocess.CompletedProcess[str]]) -> str | None:
    try:
        done = run(command, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return type(exc).__name__
    return (done.stdout or done.stderr).strip()[:200] if done.returncode != 0 else None


def harness(environ: Mapping[str, str]) -> str:
    return environ.get("AGENTIHOOKS_TARGET", "").strip().lower() or "claude"


def report_command(payload: Mapping[str, object], environ: Mapping[str, str]) -> list[str] | None:
    target = harness(environ)
    session_id = payload.get("session_id")
    argv = resume_argv(environ, session_id, target) if isinstance(session_id, str) else None
    if argv is None:
        return None
    seq = str(time.time_ns())
    pane = environ["HERDR_PANE_ID"]
    flags = ["--source", SOURCE, "--agent", target, "--seq", seq]
    return [environ["HERDR_BIN_PATH"], "pane", "report-agent-session", pane, *flags, "--", *argv]


def session_command(payload: Mapping[str, object], environ: Mapping[str, str]) -> list[str]:
    """The report herdr 0.9.1 takes: it keeps a session id only under its own source."""
    target = harness(environ)
    flags = ["--source", f"herdr:{target}", "--agent", target, "--seq", str(time.time_ns())]
    flags += ["--agent-session-id", str(payload["session_id"])]
    started = payload.get("source")
    if isinstance(started, str) and started:
        flags += ["--session-start-source", started]
    return [environ["HERDR_BIN_PATH"], "pane", "report-agent-session", *flags, environ["HERDR_PANE_ID"]]


def note(payload: Mapping[str, object], environ: Mapping[str, str]) -> None:
    """Leave the agent of this session, its conversation and the command stored for it in the journal of its pane,
    when it is the pane's own agent and not a run that gives one answer."""
    target = harness(environ)
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id or target not in HOMES or not holds_pane(environ):
        return
    if pane_restore.one_shot(target, agent_command()):
        return
    try:
        pane_restore.note_agent(payload, environ, target, stored_argv(environ, session_id, target))
    except OSError as exc:
        log("pane restore journal failed", {"error": type(exc).__name__})


def kick(payload: Mapping[str, object], environ: Mapping[str, str] | None = None) -> bool:
    active = os.environ if environ is None else environ
    settled = dict(active)
    if pane_restore.shell_pid(active):
        settled[HELD] = "1" if started_by_pane_shell(active) else "0"
    note(payload, settled)
    if report_command(payload, settled) is None:
        return False
    from hooks._async import fork_and_call

    fork_and_call(report, dict(payload), settled, timeout_sec=90, task_name="herdr-resume-report")
    return True
