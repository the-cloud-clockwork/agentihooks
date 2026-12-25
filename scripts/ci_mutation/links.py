from pathlib import Path


def restore_links(work: Path = Path()) -> None:
    """Make each file under mutants/ of the work folder whose source is a link that link again, since mutmut copies
    what a link names."""
    mutants = work / "mutants"
    for path in list(mutants.rglob("*")):
        source = work / path.relative_to(mutants)
        if source.is_symlink() and path.is_file() and not path.is_symlink():
            path.unlink()
            path.symlink_to(source.readlink())
