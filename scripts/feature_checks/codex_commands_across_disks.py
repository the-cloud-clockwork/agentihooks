"""Live check that the installed render gives a Codex home on another disk a copy of each command, over a throwaway
folder where the hard link is refused."""

import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

COMMAND = "---\ndescription: Probe\n---\nGo.\n"


def _refused(code: int) -> Any:
    return patch.object(Path, "hardlink_to", Mock(side_effect=OSError(code, os.strerror(code))))


def copied() -> bool:
    """Whether a command is a hard link on one disk, a copy that follows its file across disks, and a stop on any other
    link error."""
    from scripts.profiles import render

    install = cast(Any, render)
    with TemporaryDirectory() as folder:
        skills, commands = Path(folder, "skills"), Path(folder, "commands")
        skills.mkdir()
        commands.mkdir()
        command, skill = commands / "probe.md", skills / "probe" / "SKILL.md"
        command.write_text(COMMAND)

        def same() -> bool:
            return skill.read_bytes() == command.read_bytes() and install._commands_fresh(skills, commands)

        try:
            install._link_commands(skills, commands)
            linked = skill.samefile(command)
            with _refused(errno.EXDEV):
                install._link_commands(skills, commands)
                kept = same() and not skill.samefile(command)
                command.write_text(COMMAND + "Then report.\n")
                seen = not install._commands_fresh(skills, commands)
                install._link_commands(skills, commands)
                followed = same()
        except OSError:
            return False
        try:
            with _refused(errno.EPERM):
                install._link_commands(skills, commands)
        except PermissionError:
            return linked and kept and seen and followed
        return False
