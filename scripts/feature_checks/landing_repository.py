"""Live check that a landing counts for a task only in the repository of its issue or branch and only when it is younger
than the task, asked of the installed search over answers of git made up for it, with no repository or network read."""

from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from unittest.mock import patch

from scripts.swarm import done_gate, naming, publish, stack
from scripts.swarm.store import AgentRecord, SwarmError

OWN, OTHER = "https://github.com/o/own", "https://github.com/o/other"
SHA = "d" * 40
ADDED_MS = 1_798_000_000_000
NUMBERED, NAMED = "Probe (#7)", "Probe; task t-probe"
TASK: dict[str, Any] = {"id": "t-probe", "issue_url": f"{OWN}/issues/7", "added_at": ADDED_MS}


def _searched(site: str, message: str) -> tuple[str, bool]:
    """The link the search gives while the one commit dev of the site holds carries message, and whether it asked git
    for no commit older than the task."""
    asked: list[str] = []

    def git(argv: list[str]) -> CompletedProcess[str]:
        asked.extend(argv)
        said = f"{SHA} {message}" if "log" in argv else site if "get-url" in argv else ""
        return CompletedProcess(argv, 0, stdout=said, stderr="")

    agent = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", TASK["id"])
    with (
        patch.object(stack, "shell", git),
        patch.object(publish, "task_repositories", return_value=[Path("/probe")]),
        patch.object(publish, "task_worktrees", return_value=iter(())),
    ):
        try:
            link = stack.landing_link(dict(TASK), agent, "")
        except SwarmError:
            return "", False
    return link, f"--since-as-filter=@{ADDED_MS // 1000}" in asked


def _closes(site: str, message: str) -> bool:
    def landed(url: str) -> str:
        return message

    return not done_gate.off_dev(TASK, f"{site}/commit/{SHA}", landed)


def judged() -> bool:
    """Whether the search and the close take the number from the own repository alone and the name from any."""
    found = [_searched(site, text) for site, text in ((OTHER, NUMBERED), (OWN, NUMBERED), (OTHER, NAMED))]
    closed = [_closes(site, text) for site, text in ((OTHER, NUMBERED), (OWN, NUMBERED), (OTHER, NAMED))]
    wanted = [("", True), (f"{OWN}/commit/{SHA}", True), (f"{OTHER}/commit/{SHA}", True)]
    return found == wanted and closed == [False, True, True]
