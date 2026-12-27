import os
from pathlib import Path
from shlex import quote
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.swarm import naming


def _refused(command: str, cwd: Path) -> bool:
    from hooks.context import venv_guard
    from hooks.hook_manager import BlockAction

    try:
        venv_guard.check_venv_guard({"tool_input": {"command": command}, "cwd": str(cwd)})
    except BlockAction:
        return True
    return False


def follows_later_folders() -> bool:
    with TemporaryDirectory(prefix=naming.build("engineer", "a1b2c3", 1)) as temporary:
        own, other = (Path(temporary) / name for name in ("own", "other"))
        for project in (own, other):
            project.mkdir()
            (project / "pyproject.toml").write_text("[project]\nname = 'proof'\n")
        (own / "sub").mkdir()
        target, sub = quote(str(other)), quote(str(own / "sub"))
        cases = [
            (f"true && cd {target} && uv run --active pytest", True),
            (f"cd {sub} && cd {target} && uv sync --active", True),
            (f"(cd {target} && uv run --active pytest)", True),
            ("uv run --active pytest", False),
            (f"(cd {target} && true) && uv run --active pytest", False),
        ]
        with patch.dict(os.environ, {"VIRTUAL_ENV": str(own / ".venv")}):
            return all(_refused(command, own) == refused for command, refused in cases)
