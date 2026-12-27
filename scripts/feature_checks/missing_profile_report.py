"""Live check that a launch on a stored login goes on when its profile report file is gone, asked of the installed
launch code in an empty home of its own. It starts no agent and reads no stored login."""

import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def launches() -> bool:
    """Whether a launch asked twice with a missing report gets its folder and one line that names the file, a pending
    report is still moved, one of an earlier launch is left alone, and a broken one is refused."""
    from scripts import master_claude_login as login
    from scripts.profiles import binding
    from scripts.routing import claude_ai

    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder) / "ah"),
        patch.object(binding, "rehome") as moved,
        contextlib.redirect_stderr(io.StringIO()) as said,
    ):
        rendered, slot = Path(folder) / "claude", login.home(1)
        for home in (rendered, slot):
            home.mkdir(parents=True)

        def folder_of(report: Path) -> str:
            environ = {
                "CLAUDE_CONFIG_DIR": str(rendered),
                "AGENTIHOOKS_AGENT_NAME": "probe",
                binding.REPORT: str(report),
            }
            return claude_ai.session(environ, slot, "")["CLAUDE_CONFIG_DIR"]

        def written(name: str, text: str) -> Path:
            report = Path(folder) / name
            report.write_text(text)
            return report

        gone = Path(folder) / "gone"
        homes = {folder_of(gone), folder_of(gone), folder_of(written("earlier", json.dumps({"state": "validated"})))}
        named = [str(gone) in line for line in said.getvalue().splitlines()] == [True]
        pending = written("pending", json.dumps({"state": "pending"}))
        [home] = homes | {folder_of(pending)}
        moves = [call.args for call in moved.call_args_list]
        try:
            folder_of(written("broken", "{"))
        except json.JSONDecodeError:
            return named and moves == [(pending, Path(home))]
    return False
