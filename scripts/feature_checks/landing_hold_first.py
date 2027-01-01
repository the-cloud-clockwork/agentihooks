"""Live check that a landing held by a stop of landings leaves its worktree alone and an exempt one lands rebased, over
throwaway repositories and a store in memory."""

import io
import os
import subprocess
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

SETTINGS = {
    "user.name": "probe",
    "user.email": "probe@example.invalid",
    "commit.gpgsign": "false",
    "core.hooksPath": "/dev/null",
}


def _git(root: Path, *words: str) -> str:
    command = ["git", "-C", str(root), *words]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def _commit(root: Path, name: str) -> None:
    (root / name).write_text("words\n")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", name)


def _moved(folder: Path) -> tuple[Path, Path]:
    """A remote whose dev moved on and the worktree of a task that stands on the older dev."""
    remote, dev, work = folder / "remote.git", folder / "dev", folder / "work"
    _git(folder, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(folder, "clone", "-q", str(remote), str(dev))
    _git(dev, "checkout", "-q", "-B", "dev")
    _commit(dev, "base.md")
    _git(dev, "push", "-q", "origin", "dev")
    _git(folder, "clone", "-q", "-b", "dev", str(remote), str(work))
    _git(work, "checkout", "-q", "-b", "task")
    _commit(work, "mine.md")
    _commit(dev, "theirs.md")
    _git(dev, "push", "-q", "origin", "dev")
    return remote, work


def _plays(remote: Path, work: Path) -> bool:
    from scripts.swarm import fresh_proof, landing, landing_stop, naming, store
    from scripts.swarm.store import AgentRecord, SwarmError

    records = cast(Any, fresh_proof)._LabRecords()
    redis, now = cast(Any, fresh_proof)._lab_client(records), records.now_ms()
    agent = AgentRecord(naming.build("engineer", "a1b2c3", 9), "eng", "probe")
    identity = {"AGENTIHOOKS_AGENT_NAME": agent.name, "AGENTIHOOKS_SWARM": "", "AGENTIHOOKS_SWARM_TASK": agent.task}
    landing_stop.start(redis, landing_stop.Stop(("o/r",), now, now + 60_000, "a play", "probe"))

    def refusal() -> str:
        try:
            landing.land("probe", agent, "", cast(Any, None), Mock())
        except SwarmError as refused:
            return str(refused)
        return ""

    with (
        patch.dict(os.environ, identity),
        patch.object(store, "redis_client", return_value=redis),
        patch.object(landing_stop, "now_ms", return_value=now),
        patch.object(landing.publish, "publishing_root", return_value=(work, work, {})),
        patch.object(landing.publish, "gate_python", return_value="python"),
        patch.object(landing.swarm_heartbeat, "outcome"),
        patch.object(landing, "_check"),
        patch.object(landing, "judge"),
        redirect_stderr(io.StringIO()),
    ):
        refs = _git(work, "show-ref", "--head")
        held = landing_stop.STOPPED in refusal() and _git(work, "show-ref", "--head") == refs
        landing_stop.exempt(redis, [agent.task], now)
        return (
            held
            and refusal() == ""
            and _git(remote, "log", "--format=%s", "dev").split()[:2]
            == [
                "mine.md",
                "theirs.md",
            ]
        )


def holds() -> bool:
    settings = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": str(len(SETTINGS))}
    for index, (key, value) in enumerate(SETTINGS.items()):
        settings |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value}
    with TemporaryDirectory(prefix="landing-hold-") as folder, patch.dict(os.environ, settings):
        return _plays(*_moved(Path(folder)))


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
