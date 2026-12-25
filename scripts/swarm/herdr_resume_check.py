"""The fresh session checks that a herdr which takes no resume command still gets the session id it reopens a pane with,
and that one which takes it gets the pane's own account, login and profile."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

KNOWN = frozenset(
    {"--source", "--agent", "--seq", "--agent-session-id", "--agent-session-path", "--session-start-source"}
)
PANE = {"HERDR_ENV": "1", "HERDR_PANE_ID": "probe:p1", "HERDR_BIN_PATH": "herdr"}


def herdr_resume_reported() -> bool:
    """Whether the session start hook, answered as herdr 0.9.1 answers, leaves the session id of a routed Claude and
    Codex pane under herdr's own source, and none of a swarm pane."""
    from hooks.lifecycle import herdr_resume

    def left(**environ: str) -> list[tuple[str, str, str]]:
        kept: list[tuple[str, str, str]] = []

        def herdr(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            given, args = {"pane": ""}, iter(command[3:])
            for arg in args:
                if not arg.startswith("-"):
                    given["pane"] = arg
                elif arg in KNOWN:
                    given[arg] = next(args, "")
                else:
                    return subprocess.CompletedProcess(command, 2, "", f"unknown option: {arg}\n")
            if given.get("--source") == f"herdr:{given.get('--agent')}" and "--agent-session-id" in given:
                kept.append((given["pane"], given["--source"], given["--agent-session-id"]))
            return subprocess.CompletedProcess(command, 0, "", "")

        def at_once(report: Callable[..., bool], *args: Any, **_: object) -> None:
            report(*args, herdr)

        with patch("hooks._async.fork_and_call", at_once), patch.object(herdr_resume, "log"):
            herdr_resume.kick({"session_id": "probe", "source": "startup"}, {**PANE, **environ})
        return kept

    return (
        left(AH_CC_TOKEN_probe="1") == [("probe:p1", "herdr:claude", "probe")]
        and left(AGENTIHOOKS_TARGET="codex", AH_CX_TOKEN_probe="1") == [("probe:p1", "herdr:codex", "probe")]
        and left(AH_CC_TOKEN_probe="1", AGENTIHOOKS_SWARM="probe") == []
    )


def _kept(**environ: str) -> list[list[str]]:
    """The commands the session start hook leaves with the shared herdr release, which refuses the first as herdr does
    before it detects the agent."""
    from hooks.lifecycle import herdr_resume

    asked: list[list[str]] = []
    pauses: list[float] = []

    def herdr(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1] == "status":
            return subprocess.CompletedProcess(command, 0, json.dumps({"version": _release()}), "")
        asked.append(command[command.index("--") + 1 :] if "--" in command else [])
        early = len(asked) == 1
        return subprocess.CompletedProcess(command, int(early), "resume_not_accepted" if early else "", "")

    def at_once(report: Callable[..., bool], *args: Any, **_: object) -> None:
        report(*args, herdr, pauses.append)

    with patch("hooks._async.fork_and_call", at_once), patch.object(herdr_resume, "log"):
        herdr_resume.kick({"session_id": "probe", "source": "startup"}, {**PANE, **environ})
    return asked[1:]


def _release() -> str:
    from scripts import herdr_policy

    return str(herdr_policy.load()["artifact"]["version"])


def herdr_pane_own_account() -> bool:
    """Whether the shared herdr release takes a resume command, and the session start hook leaves the account and the
    profile home of a routed Claude and Codex pane."""
    claude = ["env", "CLAUDE_CONFIG_DIR=/probe", "agentihooks", "claude", "--route", "own", "--resume", "probe"]
    codex = ["env", "CODEX_HOME=/probe", "agentihooks", "codex", "--route", "own", "resume", "probe"]
    return (
        tuple(int(part) for part in _release().split(".")) >= (0, 9, 2)
        and _kept(AH_CC_TOKEN_own="1", CLAUDE_CONFIG_DIR="/probe") == [claude]
        and _kept(AGENTIHOOKS_TARGET="codex", AH_CX_TOKEN_own="1", CODEX_HOME="/probe") == [codex]
    )


def herdr_pane_own_login() -> bool:
    """Whether the session start hook names the API or the interactive login of a Claude and Codex pane, also beside a
    pool token of the same name, and leaves a pane on a stored master login a line for its shell and no agent."""
    from hooks import config

    stored = str(Path(config.AGENTIHOOKS_HOME) / "master-login" / "claude")
    named = all(
        _kept(AH_CC_TOKEN_own="1", **{marker: "1"})
        == [["agentihooks", "claude", "--route", route, "--resume", "probe"]]
        and _kept(AGENTIHOOKS_TARGET="codex", AH_CX_TOKEN_own="1", **{marker: "1"})
        == [["agentihooks", "codex", "--route", route, "resume", "probe"]]
        for marker, route in (("AH_ROUTE_API", "api"), ("AH_ROUTE_INTERACTIVE_own", "interactive"))
    )
    left = _kept(AH_ROUTE_INTERACTIVE_own="1", CLAUDE_CONFIG_DIR=stored)
    return named and [command[0] for command in left] == ["echo"]
