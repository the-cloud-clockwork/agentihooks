from pathlib import Path


def _relink(dst: Path, items: dict[str, Path]) -> None:
    dst.mkdir(exist_ok=True)


def _deferred_folders(dst: Path, deferred: dict[str, Path]) -> None:
    dst.mkdir(exist_ok=True)


# ruleid: profile-disclosure-deferred-skill-folders
def render_claude_bad(out: Path, skills: dict[str, Path] | None, front: list[str]) -> None:
    if skills is not None:
        _relink(out / "skills", {name: path for name, path in skills.items() if name in front})


# ok: profile-disclosure-deferred-skill-folders
def render_claude_good(out: Path, skills: dict[str, Path] | None, front: list[str]) -> None:
    if skills is not None:
        _relink(out / "skills", {name: path for name, path in skills.items() if name in front})
        _deferred_folders(out / "skills", {name: path for name, path in skills.items() if name not in front})
