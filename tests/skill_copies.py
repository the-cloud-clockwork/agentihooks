"""What a skill an install or a render put in place looks like: a real folder that holds what its source holds."""

from pathlib import Path


def copied(folder: Path, source: Path | None = None) -> bool:
    from scripts.profiles import skills_cache

    if folder.is_symlink() or not (folder / "SKILL.md").is_file():
        return False
    return source is None or skills_cache.digest(folder) == skills_cache.digest(source)
