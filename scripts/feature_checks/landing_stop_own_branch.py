import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch


def holds() -> bool:
    from hooks.context import landing_stop as hook
    from scripts.swarm import fresh_proof, landing_stop, naming, panic, store

    lab = cast(Any, fresh_proof)
    records = lab._LabRecords()
    redis = lab._lab_client(records)
    now = records.now_ms()
    who = naming.build("engineer", "a1b2c3", 9)
    identity = {"AGENTIHOOKS_AGENT_NAME": who, "AGENTIHOOKS_SWARM": "", "AGENTIHOOKS_SWARM_TASK": ""}
    names = cast(Any, naming)
    branch = names.worktree(identity)
    repository = panic.REPOS[0]
    stop = landing_stop.Stop((repository,), now, now + 60_000, "isolated command check", who, ())
    landing_stop.start(redis, stop)

    with TemporaryDirectory(prefix="landing-stop-") as temporary:
        root = Path(temporary)
        primary, work = root / "primary", root / "work"
        for directory, name in ((primary, "dev"), (work, branch)):
            subprocess.run(["git", "init", "-q", "-b", name, str(directory)], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(directory), "remote", "add", "origin", f"https://github.com/{repository}.git"],
                check=True,
                capture_output=True,
            )

        def held(command: str, directory: Path = work, cwd: Path = primary) -> bool:
            return bool(
                hook.checked(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": command, "workdir": str(directory)},
                        "cwd": str(cwd),
                    }
                )
            )

        with (
            patch.dict(os.environ, identity),
            patch.object(store, "redis_client", return_value=redis),
            patch.object(landing_stop, "now_ms", return_value=now),
        ):
            own = not held("git push origin HEAD")
            protected = all(held(f"git push origin HEAD:{target}") for target in ("dev", "main", "master"))
            inverse = held("git push origin HEAD", primary, work)
            unreadable = held("git push origin HEAD:$TARGET") and held("git push origin HEAD", root / "missing")
        return own and protected and inverse and unreadable


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
