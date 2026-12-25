"""Link a Claude-shaped repo's skills where Codex looks for them.

Codex scans `<repo>/.agents/skills`, never `<repo>/.claude/skills`. The link is
the one thing agentihooks writes inside a repo, with its line in the local
exclude file. It adds no text to a session.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from hooks.common import log

_MAX_WALK_UP = 10


def _repo_root(cwd: str) -> Path | None:
    """The repo root for *cwd*, or None when there is no Claude-shaped project."""
    if not cwd or not os.path.isdir(cwd):
        return None
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            root = Path(out.stdout.strip())
            if (root / ".claude").is_dir():
                return root
    except (OSError, subprocess.SubprocessError):
        pass

    current = Path(cwd)
    for _ in range(_MAX_WALK_UP):
        if (current / ".claude").is_dir():
            return current
        if current.parent == current:
            break
        current = current.parent
    return None


def _git_dir(root: Path) -> Path | None:
    """The COMMON git dir — a linked worktree's own gitdir has no info/exclude."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    path = Path(out.stdout.strip())
    if not path.is_absolute():
        path = (root / path).resolve()
    return path if path.is_dir() else None


def _exclude_locally(root: Path, entry: str) -> None:
    """Add *entry* to the repo's local excludes — never .gitignore, which is committed."""
    git_dir = _git_dir(root)
    if git_dir is None:
        return
    exclude = git_dir / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text() if exclude.exists() else ""
        if entry in existing.split("\n"):
            return
        with exclude.open("a") as fh:
            if existing and not existing.endswith("\n"):
                fh.write("\n")
            fh.write(f"{entry}\n")
        log("project_bridge: local exclude added", {"repo": str(root), "entry": entry})
    except OSError as e:
        log("project_bridge: exclude write failed", {"repo": str(root), "error": str(e)})


def ensure_skills_root(root: Path) -> None:
    """Expose `<repo>/.claude/skills` at `<repo>/.agents/skills`, codex's repo skill root."""
    source = root / ".claude" / "skills"
    if not source.is_dir():
        return
    link = root / ".agents" / "skills"
    target = Path("..") / ".claude" / "skills"
    try:
        if link.is_symlink():
            if os.readlink(link) == str(target):
                return
            link.unlink()
        elif link.exists():
            log("project_bridge: skills root is not a symlink — left alone", {"path": str(link)})
            return
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
        log("project_bridge: skills root linked", {"link": str(link)})
    except OSError as e:
        log("project_bridge: skills link failed", {"link": str(link), "error": str(e)})
        return
    _exclude_locally(root, "/.agents/")


def link_repo_skills(cwd: str) -> None:
    """Link the skills of the Claude-shaped repo at *cwd* for a host that does not scan .claude/skills."""
    from hooks.targets.capabilities import needs_repo_skills_link

    if not needs_repo_skills_link():
        return
    root = _repo_root(cwd)
    if root is not None:
        ensure_skills_root(root)
