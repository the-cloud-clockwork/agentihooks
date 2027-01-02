"""Live check that the installed canary runner lets its launcher route with the state of an install and never with a
folder that is none: no session starts and no account is read."""

from pathlib import Path
from tempfile import TemporaryDirectory

STATE = "AGENTIHOOKS_HOME"


def holds() -> bool:
    """Whether a folder without an install's settings is left out of the launch and an install elsewhere is kept."""
    from scripts.doctrine import canary

    with TemporaryDirectory() as name:
        other, install = Path(name) / "other", Path(name) / "install"
        for folder in (other, install):
            folder.mkdir()
        (install / ".env").touch()
        routed = [canary.launcher_environment({"HOME": name, STATE: str(folder)}) for folder in (other, install)]
    return routed == [{"HOME": name}, {"HOME": name, STATE: str(install)}]
