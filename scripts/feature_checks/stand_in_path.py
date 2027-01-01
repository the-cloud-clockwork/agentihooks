import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def plant(place: Path, name: str) -> None:
    place.mkdir(parents=True)
    program = place / name
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)


@contextmanager
def session(unwanted: str, program: str) -> Generator[tuple[Path, Path]]:
    with TemporaryDirectory() as folder:
        first, tools = Path(folder, unwanted), Path(folder, "tools")
        plant(tools, program)
        with (
            patch.dict(os.environ, {"PATH": os.pathsep.join((str(first), "/mnt/data/bin", str(tools)))}),
            patch("scripts.dependency_environment.SYSTEM_FOLDERS", (str(Path(folder, "system")),)),
            patch("pathlib.Path.home", return_value=Path(folder, "home")),
        ):
            yield first, tools
