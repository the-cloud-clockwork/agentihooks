"""The ``agentup`` shell function and the pane restore line that follow the ``agenti`` alias in the managed block."""

from pathlib import Path

from scripts import pane_restore

FUNCTION = Path(__file__).parent / "shell" / "agentup.bash"


def shell_lines() -> str:
    return FUNCTION.read_text(encoding="utf-8") + pane_restore.shell_line()
