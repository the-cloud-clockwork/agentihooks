"""Live check that the installed timer of the operator's progress email gets its yes or no from the loaded skill in a home
folder of any name, played over a throwaway home and a stand in for the agentihooks command, so no email is asked for."""

import ast
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

SLUG, REPO = "probe", "repo"
SKILL = "swarm-progress-notification-email"
COMMAND = f"""#!/usr/bin/env bash
case "$*" in
  "seat show") echo "slave@{SLUG}" ;;
  "progress-email due {REPO}") echo "$DUE" ;;
  *) exit 2 ;;
esac
"""


def _text() -> str:
    """The text the installed code gives the timer."""
    from scripts.swarm import seat_crons
    from scripts.swarm.store import SwarmConfig

    where = seat_crons.place(SwarmConfig(SLUG, f"/work/{REPO}", 1, 1), Path.home())
    cron = next(cron for cron in seat_crons.CRONS if cron.expression == seat_crons.EMAIL_CHECK)
    return seat_crons._text(cron, where)  # pyright: ignore[reportPrivateUsage]


def _skill_text(script: Path) -> str:
    """The text the skill's activation gives the same timer, read from its PROMPT without running it."""
    named = {
        target.id: node.value
        for node in ast.parse(script.read_text()).body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return str(ast.literal_eval(named["PROMPT"])).format(repo=REPO) if "PROMPT" in named else ""


def holds() -> bool:
    """Whether the installed code and the loaded skill give the timer one text, and its command answers yes when the
    email is due and no when it is not, for a session that names its profile home and for one that has only its home
    folder."""
    from hooks.context import profile_chain

    roots = profile_chain.bundle_roots(cast(Any, profile_chain).read_state())
    folders = [root / "profiles/master/.claude/skills" / SKILL for _, root in roots]
    skill = next((folder for folder in folders if (folder / "scripts/activate.py").is_file()), None)
    text = _text()
    command = text.partition("`")[2].partition("`")[0]
    if skill is None or not command or _skill_text(skill / "scripts/activate.py") != text:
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
