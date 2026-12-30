"""Who is calling an agentihooks MCP tool.

The server is one long lived process shared by every session on the machine, so its own environment names whichever
shell started it and never the caller. The answer arrives with the request: as an argument, as a header the harness
fills from the session's own variables, or as the process at the other end of the connection. Code that runs a tool
inside the session's own process, the agentihooks CLI among it, keeps reading its environment.
"""

import os
from collections.abc import Mapping

WORKER_RUN = "AGENTIHOOKS_WORKER_RUN"
LEDGER_TOKEN = "AGENTIHOOKS_LEDGER_AGENT_TOKEN"
GRANT_VARIABLES = ("AGENTIHOOKS_SESSION_PRINCIPAL", "AGENTIHOOKS_SESSION_CORPUS", "AGENTIHOOKS_SESSION_PROJECTS")
CALLER_VARIABLES = (
    "AGENTIHOOKS_AGENT_NAME",
    "AGENTIHOOKS_SWARM",
    "AGENTIHOOKS_SWARM_LANE",
    "AGENTIHOOKS_SWARM_TASK",
    "AGENTIHOOKS_PROFILE",
    WORKER_RUN,
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "COPILOT_HOME",
    "PWD",
)
TARGET = "AGENTIHOOKS_TARGET"
SESSION_VARIABLES = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID")
UNKNOWN_FOLDER = "this server cannot tell which folder the caller works in: pass an absolute path"

_ENV_FALLBACK_ALLOWED = True


def set_env_fallback_allowed(allowed: bool) -> None:
    """Enable or disable environment-based caller resolution process-wide."""
    global _ENV_FALLBACK_ALLOWED
    _ENV_FALLBACK_ALLOWED = allowed


def env_fallback_allowed() -> bool:
    return _ENV_FALLBACK_ALLOWED


def header(variable: str) -> str:
    """The request header that carries a caller variable."""
    return "x-agentihooks-" + variable.removeprefix("AGENTIHOOKS_").lower().replace("_", "-")


def registration_headers(target: str) -> dict[str, str]:
    """The headers a harness registration sends: its name, and each caller variable as a reference it expands itself.

    Only Claude Code and Codex fill a reference; every other client would send it as it stands, and a value baked in
    would name the shell that wrote the registration, so it gets none. A home that keeps a secret for its own servers adds
    a reference to it, which the Copilot writer fills; an entry printed for any other client does not.
    """
    from scripts import local_secret

    filled = CALLER_VARIABLES if target in ("claude", "codex") else ()
    secret = local_secret.reference() if target in ("claude", "codex", "copilot") else {}
    return {header(TARGET): target, **{header(name): f"${{{name}:-}}" for name in filled}, **secret}


def caller_environ() -> Mapping[str, str]:
    """This machine's settings with the caller's own identity in them, and no identity the request does not carry.

    What a header must not decide comes from the calling process itself: whether it is a worker run, its session grant
    and its ledger token.
    """
    if _ENV_FALLBACK_ALLOWED:
        return os.environ
    from fastmcp.server.dependencies import get_http_headers

    from hooks.mcp._peer import caller_pid, environment

    dropped = {*CALLER_VARIABLES, *SESSION_VARIABLES, TARGET, LEDGER_TOKEN, "AGENTIHOOKS_SWARM_LAUNCHER"}
    sent = get_http_headers()
    carried = {name: sent.get(header(name), "") for name in (*CALLER_VARIABLES, TARGET)}
    if agent := sent.get("x-agentihooks-agent"):
        carried["AGENTIHOOKS_AGENT_NAME"] = agent
    return {
        **{name: value for name, value in os.environ.items() if name not in dropped},
        **{name: value for name, value in carried.items() if value and not value.startswith("${")},
        **environment(caller_pid(), (WORKER_RUN, LEDGER_TOKEN, *GRANT_VARIABLES)),
    }


def caller_value(name: str) -> str:
    """One caller variable as the request states it, "" when it names none. A claim: it may choose what a read shows."""
    if _ENV_FALLBACK_ALLOWED:
        return os.environ.get(name, "")
    from fastmcp.server.dependencies import get_http_headers

    value = get_http_headers().get(header(name), "")
    return "" if value.startswith("${") else value


def launched_with(name: str) -> Mapping[str, str]:
    """One variable as the calling process was started with it, no claim of a header; empty when it cannot be read."""
    if _ENV_FALLBACK_ALLOWED:
        return os.environ
    from hooks.mcp._peer import caller_pid, environment

    return environment(caller_pid(), (name,))


def caller_folder() -> str:
    """The folder the caller works in."""
    folder = os.getcwd() if _ENV_FALLBACK_ALLOWED else caller_environ().get("PWD", "")
    if not folder:
        raise ValueError(UNKNOWN_FOLDER)
    return folder


def caller_folder_source() -> str:
    if _ENV_FALLBACK_ALLOWED:
        return "dedicated server process cwd"
    from fastmcp.server.dependencies import get_http_headers

    sent = get_http_headers()
    name = header("PWD")
    helper = sent.get("x-agentihooks-helper-pwd", "")
    helper_folder = repr(helper) if helper else "not carried"
    return f"request header {name}={sent.get(name, '')!r}; headers helper cwd={helper_folder}"


def caller_path(path: str) -> str:
    """The path as the caller means it: a relative one starts at the caller's folder, not at the server's."""
    return path if _ENV_FALLBACK_ALLOWED or os.path.isabs(path) else os.path.join(caller_folder(), path)


def resolve_session_id(explicit: str = "") -> str:
    """The calling session's id: the argument, else the one session of the calling process, else "".

    Callers decide whether an empty answer is fatal. Refusing to act beats acting as the wrong agent.
    """
    if explicit:
        return explicit
    if _ENV_FALLBACK_ALLOWED:
        return os.getenv("CLAUDE_CODE_SESSION_ID", "") or os.getenv("CLAUDE_SESSION_ID", "")
    from hooks.context.broadcast import live_session_ids
    from hooks.mcp._peer import caller_pid

    pid = caller_pid()
    sessions = live_session_ids(pid) if pid else []
    return sessions[0] if len(sessions) == 1 else ""
