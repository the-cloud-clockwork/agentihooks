"""Live check that the installed hive unit text, written with a PATH that begins with a guard folder of a rendered home,
names neither that folder nor one below /mnt and still names the folder of a tool the service starts."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def own_path() -> bool:
    from scripts.hive import daemon
    from scripts.profiles.homes import HOMES

    with TemporaryDirectory() as folder:
        guard, tools = Path(folder, HOMES, "ended", "rm-guard"), Path(folder, "tools")
        for place in (guard, tools):
            place.mkdir(parents=True)
            program = place / "herdr"
            program.write_text("#!/bin/sh\n")
            program.chmod(0o755)
        path = os.pathsep.join((str(guard), "/mnt/data/bin", str(tools)))
        with (
            patch.dict(os.environ, {"PATH": path}),
            patch("scripts.dependency_environment.SYSTEM_FOLDERS", ("/usr/bin", "/bin")),
            patch("pathlib.Path.home", return_value=Path(folder, "home")),
        ):
            text = daemon.unit("/installed/bin/agentihooks")
    return str(tools) in text and str(guard) not in text and "/mnt" not in text
