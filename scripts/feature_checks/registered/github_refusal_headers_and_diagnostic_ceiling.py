import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import github_app_cli, github_diagnostics
from scripts.swarm import github_reads, naming, run_wait


def named() -> bool:
    now = [1000.0]
    endpoint = "repos/owner/repo/actions/runs/42"
    commands: list[list[str]] = []

    def request(command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        if now[0] < 1120:
            output = b"HTTP/2.0 403 Forbidden\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 1120\r\n\r\n{}"
            return subprocess.CompletedProcess(command, 1, output, b"API rate limit exceeded")
        return subprocess.CompletedProcess(command, 0, json.dumps({"status": "completed"}).encode(), b"")

    with TemporaryDirectory() as folder:
        home = Path(folder)
        with (
            patch.object(run_wait, "_backoff_home", lambda: home),
            patch.object(github_reads, "home", lambda: home / "reads"),
            patch.object(run_wait, "_now", lambda: now[0]),
            patch.object(subprocess, "run", request),
            patch.object(github_app_cli, "signed", return_value=None),
        ):
            try:
                run_wait.read(endpoint, "fresh.response")
            except run_wait.RateLimited:
                pass
            else:
                return False
            if json.loads((home / "github-backoff.json").read_text())["until"] != 1120 or len(commands) != 1:
                return False
            now[0] = 1120
            if run_wait.read(endpoint, "fresh.response")["status"] != "completed":
                return False
            agent = naming.build("engineer", "123456", 1)
            command = ["gh", "api", f"{endpoint}/jobs"]
            with patch.object(github_diagnostics, "CEILING", 2):
                answers = [github_diagnostics.admit(command, agent, now[0]) for _ in range(3)]
            return answers[:2] == [None, None] and answers[2] is not None and github_diagnostics.CEILING == 300


check = named
