import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def holds() -> bool:
    from scripts.swarm import github_reads

    with TemporaryDirectory() as folder:
        for missing in ("error", "empty"):
            fetched: list[str] = []

            def fetch() -> str:
                fetched.append(missing)
                return f"planted log {len(fetched)}"

            result = subprocess.CompletedProcess(["gh"], 0, stdout="")
            error = subprocess.CalledProcessError(1, ["gh"])
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(github_reads, "home", return_value=Path(folder)),
                patch.object(
                    github_reads.subprocess,
                    "run",
                    return_value=result,
                    side_effect=error if missing == "error" else None,
                ),
            ):
                try:
                    first = github_reads.job_log("repos/planted/jobs/1/logs", fetch)
                    second = github_reads.job_log("repos/planted/jobs/1/logs", fetch)
                except (OSError, subprocess.SubprocessError):
                    return False
            if (first, second) != ("planted log 1", "planted log 2") or len(fetched) != 2:
                return False
        return not any(Path(folder).iterdir())
