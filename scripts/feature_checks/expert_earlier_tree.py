"""Whether an expert lands the worktree an earlier expert of its lineage left, and no stranger's."""

import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts.swarm import expert_commands, expert_launch, expert_lineage, fresh_checks, landing, naming
from scripts.swarm.store import AgentRecord, SwarmError

EARLIER, SUCCESSOR, STRANGER = (naming.build(expert_launch.LANE, "0" * 6, number) for number in (1, 2, 3))


def lands(earlier: str) -> bool:
    """Whether the successor lands the current worktree once the history of its seat names that earlier expert."""
    store = Mock()
    store.seats.history.return_value = [{"occupant": earlier}, {"occupant": SUCCESSOR}]
    try:
        landing.command(store, "probe", AgentRecord(SUCCESSOR, expert_launch.LANE, "probe"), Mock(), "")
    except SwarmError:
        return False
    return True


def landing_and_note() -> bool:
    """Whether an expert lands its own worktree and the one an earlier expert of its lineage left, and a publish asks
    for a changelog note only while dev holds none named after the branch."""
    return fresh_checks.expert_landing_and_note() and left_tree_lands()


def left_tree_lands() -> bool:
    """Whether the successor lands the worktree the earlier expert left and is refused once its history names another."""
    with TemporaryDirectory() as folder:
        tree = Path(folder, "tree")
        for command in (
            ["init", "-q"],
            ["-c", "user.name=probe", "-c", "user.email=probe@example.com", "commit", "-qm", "probe", "--allow-empty"],
            ["worktree", "add", "-q", "-b", naming.plain(EARLIER), str(tree)],
        ):
            subprocess.run(["git", "-C", folder, *command], check=True, capture_output=True)
        with (
            patch.object(expert_commands, "lands"),
            patch.object(expert_lineage, "get"),
            patch.object(landing, "LedgerClient"),
            patch.object(landing.publish, "gate_python", return_value="python"),
            patch.object(landing, "onto_dev", return_value={"head": "probe"}),
            patch.object(landing, "unstopped"),
            chdir(tree),
            redirect_stdout(StringIO()),
        ):
            return lands(EARLIER) and not lands(STRANGER)
