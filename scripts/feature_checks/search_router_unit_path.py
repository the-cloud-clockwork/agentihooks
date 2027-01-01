"""Live check that the code search router's unit text, written with a PATH that begins with a dead folder,
names neither that folder nor one below /mnt and still names the folder of a tool the router starts."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def own_path() -> bool:
    from scripts import serena_router_daemon

    with TemporaryDirectory() as folder:
        dead, tools = Path(folder, "dead"), Path(folder, "tools")
        tools.mkdir()
        program = tools / "uvx"
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
        path = os.pathsep.join((str(dead), "/mnt/data/bin", str(tools)))
        with (
            patch.dict(os.environ, {"PATH": path}),
            patch("scripts.dependency_environment.SYSTEM_FOLDERS", (str(Path(folder, "system")),)),
            patch("pathlib.Path.home", return_value=Path(folder, "home")),
        ):
            text = serena_router_daemon.render_unit("/installed/bin/python")
    line = next(line for line in text.splitlines() if line.startswith('Environment="PATH='))
    return str(tools) in line and str(dead) not in line and "/mnt" not in line
