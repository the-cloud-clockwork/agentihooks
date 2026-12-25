"""The commit a test compares HEAD with, which a dev that moves on during a round never changes."""

import subprocess
from pathlib import Path


def head_base(root: Path) -> str:
    """The commit where HEAD left origin/dev, or HEAD's parent in a shallow checkout that holds no common commit."""
    command = ["git", "merge-base", "HEAD", "origin/dev"]
    return subprocess.run(command, cwd=root, capture_output=True, text=True).stdout.strip() or "HEAD^"
