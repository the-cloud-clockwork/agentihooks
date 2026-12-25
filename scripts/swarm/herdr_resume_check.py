"""The fresh session check that a herdr which takes no resume command still gets the session id it reopens a pane with."""

import subprocess
from collections.abc import Callable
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
