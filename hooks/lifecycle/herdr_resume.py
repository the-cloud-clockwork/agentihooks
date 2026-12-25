from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping

from hooks import common
from hooks.context.account_sessions import CODEX_DEFAULT, UNROUTED, codex_account_from_names, environment_account
from scripts.herdr_setup import resume_off

SOURCE = "agentihooks"
TIMEOUT_S = 3.0
FAILED = "herdr resume report failed"
NO_COMMAND = "unknown option: --"
HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
RESUME = {"claude": ["--resume"], "codex": ["resume"]}
LAUNCHER = "AGENTIHOOKS_RESUME_LAUNCHER"


log: Callable[[str, dict[str, str]], None] = getattr(common, "log")


def routed(environ: Mapping[str, str], target: str) -> bool:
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


def chosen_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str] | None:
    swarm = environ.get("AGENTIHOOKS_SWARM")
    if swarm:
        return ["echo", "agentihooks", "swarm", swarm, "reopens", environ.get("AGENTIHOOKS_AGENT_NAME") or session_id]
    launcher = environ.get(LAUNCHER, "").split()
    if launcher:
        return [*launcher, *RESUME[target], session_id]
    if routed(environ, target):
        return routed_argv(environ, session_id, target)
    return None


def routed_argv(environ: Mapping[str, str], session_id: str, target: str) -> list[str]:
    home = environ.get(HOMES[target])
    prefix = ["env", f"{HOMES[target]}={home}"] if home else []
    if target == "codex":
        return [*prefix, "agentihooks", "codex", "resume", session_id]
    return [*prefix, "agentihooks", "claude", "--agentihooks-fallback-bare", "--resume", session_id]


def report(
    payload: Mapping[str, object],
    environ: Mapping[str, str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Tell herdr how to reopen this pane; a herdr before 0.9.2 takes no command, so it gets the session id."""
    active = os.environ if environ is None else environ
    command = report_command(payload, active)
    if command is None:
        return False
    refused = refusal(command, run)
    if refused is not None and refused.startswith(NO_COMMAND) and not active.get("AGENTIHOOKS_SWARM"):
        refused = refusal(session_command(payload, active), run)
    if refused is not None:
        log(FAILED, {"error": refused})
    return refused is None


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


def kick(payload: Mapping[str, object], environ: Mapping[str, str] | None = None) -> bool:
    active = os.environ if environ is None else environ
    if report_command(payload, active) is None:
        return False
    from hooks._async import fork_and_call

    fork_and_call(report, dict(payload), dict(active), timeout_sec=10, task_name="herdr-resume-report")
    return True
