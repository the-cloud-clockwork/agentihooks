"""Read a file of the repository no package ships, from the checkout the code runs from, from dev or from the history."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GIT_S = 10


def text(path: str) -> str:
    """The text of the file at this path of the repository; CannotTell where neither place answers."""
    from scripts.feature_checks import pages_from_home

    file = ROOT / path
    if file.is_file():
        return file.read_text(encoding="utf-8")
    return pages_from_home.read(f"https://raw.githubusercontent.com/{pages_from_home.REPO}/dev/{path}")


def kept(path: str) -> str:
    """The text of the file as this build has it, asked of no network; CannotTell on a machine that holds neither a
    checkout nor the history of its build."""
    from scripts.swarm import fresh_proof
    from scripts.swarm.lab_start_check import CannotTell

    file = ROOT / path
    if file.is_file():
        return file.read_text(encoding="utf-8")
    running = fresh_proof.runtime()
    found = ""
    if running and running.history and running.history.is_dir():
        command = ["git", "-C", str(running.history), "show", f"{running.revision}:{path}"]
        try:
            found = subprocess.run(command, capture_output=True, text=True, timeout=GIT_S).stdout
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CannotTell(f"cannot tell, git gave no answer: {type(error).__name__}") from error
    if not found:
        raise CannotTell(f"cannot tell, this machine holds no copy of {path}")
    return found
