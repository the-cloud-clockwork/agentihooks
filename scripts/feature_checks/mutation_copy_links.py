"""Live check that a repository link stays a link in the copy a mutation statistics round tests: a small tree is copied
the way the mutation engine copies it, and the installed build makes its link a link again."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci_mutation import links

TARGET = Path("plain.json")


def kept() -> bool:
    """Whether the copied link names its target again, and the plain file beside it stays a plain file."""
    with TemporaryDirectory() as folder:
        work = Path(folder)
        source, copy = work / "tree", work / "mutants" / "tree"
        source.mkdir()
        (source / TARGET).write_text("{}\n")
        (source / "linked.json").symlink_to(TARGET)
        shutil.copytree(source, copy)
        copied = not (copy / "linked.json").is_symlink()
        links.restore_links(work)
        linked, plain = copy / "linked.json", copy / TARGET
        return copied and linked.is_symlink() and linked.readlink() == TARGET and not plain.is_symlink()
