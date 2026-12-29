import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts import tool_deps
from scripts.quick import member, paths, registry
from scripts.swarm import naming

ROOT = Path(__file__).resolve().parents[2]
SESSION = "quick-question-proof"


def _questions() -> tuple[bool, bool]:
    from hooks import hook_manager

    manager = cast(Any, hook_manager)
    blocked = False
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            manager.on_pre_tool_use(
                {"session_id": SESSION, "tool_name": "AskUserQuestion", "tool_input": {"questions": []}}
            )
        except manager.BlockAction:
            blocked = True
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        manager.on_elicitation({"session_id": SESSION, "mcp_server_name": "proof"})
    said = output.getvalue().strip()
    declined = bool(said) and json.loads(said) == {
        "hookSpecificOutput": {"hookEventName": "Elicitation", "action": "decline"}
    }
    return blocked, declined


def probe(folder: Path) -> bool:
    from hooks import config

    quick = paths.quick_id({"CLAUDE_CODE_SESSION_ID": "a1b2c3d4-e5f6-1234-5678-abcdef123456"})
    registry.save(
        folder,
        registry.Swarm(
            quick,
            str(folder),
            (
                registry.Seat(1, "master", "proof:p1", "claude", naming.build("master", "a1b2c3", 1)),
                registry.Seat(2, "eng-1", "proof:p2", "claude", naming.build("engineer", "a1b2c3", 1)),
            ),
        ),
    )
    answers = list[tuple[bool, bool]]()
    for seat in ("eng-1", "master", ""):
        env = {
            "HOME": str(folder),
            "PATH": os.defpath,
            "AGENTIHOOKS_HOME": str(folder),
            "LEDGER_DIR": str(folder / "ledgers"),
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_QUICK_WORKER_QUESTIONS": "enforce",
        }
        if seat:
            env.update({member.QUICK_ENV: quick, member.SEAT_ENV: seat, member.DIR_ENV: str(folder)})
        with patch.dict(os.environ, env, clear=True), patch.object(config, "AGENTIHOOKS_HOME", folder):
            answers.append(_questions())
    return answers == [(True, True), (False, False), (False, False)]


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.quick_worker_questions",
                folder,
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=60,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
