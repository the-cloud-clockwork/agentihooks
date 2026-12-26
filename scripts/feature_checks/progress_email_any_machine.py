"""Live check that the installed timer of the operator's progress email gets its yes or no from the loaded skill in a home
folder of any name, played over a throwaway home and a stand in for the agentihooks command, so no email is asked for."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

SLUG, REPO = "probe", "repo"
SKILL = "swarm-progress-notification-email"
COMMAND = f"""#!/usr/bin/env bash
case "$*" in
  "seat show") echo "slave@{SLUG}" ;;
  "progress-email due {REPO}") echo "$DUE" ;;
  *) exit 2 ;;
esac
"""


def _command() -> str:
    """The command between the backticks of the text the installed code gives the timer."""
    from scripts.swarm import seat_crons
    from scripts.swarm.store import SwarmConfig

    where = seat_crons.place(SwarmConfig(SLUG, f"/work/{REPO}", 1, 1), Path.home())
    cron = next(cron for cron in seat_crons.CRONS if cron.expression == seat_crons.EMAIL_CHECK)
    text = seat_crons._text(cron, where)  # pyright: ignore[reportPrivateUsage]
    return text.partition("`")[2].partition("`")[0]


def holds() -> bool:
    """Whether the timer's command answers yes when the email is due and no when it is not, for a session that names its
    profile home and for one that has only its home folder."""
    from hooks.context import profile_chain

    roots = profile_chain.bundle_roots(profile_chain.read_state())
    folders = [root / "profiles/master/.claude/skills" / SKILL for _, root in roots]
    skill = next((folder for folder in folders if (folder / "scripts/due_check.sh").is_file()), None)
    command = _command()
    if skill is None or not command:
        return False
    with TemporaryDirectory() as root:
        home, tools = Path(root, "someone"), Path(root, "tools")
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".claude/skills" / SKILL).symlink_to(skill.resolve())
        tools.mkdir()
        (tools / "agentihooks").write_text(COMMAND)
        (tools / "agentihooks").chmod(0o755)
        path = f"{tools}:{os.environ.get('PATH', os.defpath)}"

        def answer(due: str, **places: str) -> str:
            env = {"PATH": path, "AGENTIHOOKS_SWARM": SLUG, "DUE": due, **places}
            done = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True, timeout=30)
            return done.stdout.strip()

        named = {"HOME": root, "CLAUDE_CONFIG_DIR": str(home / ".claude")}
        return all(answer(due, **places) == due for places in (named, {"HOME": str(home)}) for due in ("yes", "no"))
