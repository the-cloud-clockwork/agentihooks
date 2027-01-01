"""Live check that the check before a push refuses a contributor page which still names a module the push removes, asked
of the installed check over two made up revisions."""

import io
from contextlib import redirect_stdout
from unittest.mock import patch

MODULE, GUIDE = "scripts/probe_removed.py", "docs/probe.md"
KEPT = {"scripts/probe_kept.py": "", GUIDE: f"`{MODULE}` and `scripts/probe_kept.py`\n"}
BASE, HEAD = "base", "HEAD"


def refused() -> bool:
    """Whether the push that removes the module fails by page and name, and one on a base without it passes."""
    removing, said = _graded({**KEPT, MODULE: ""})
    beside, _ = _graded(KEPT)
    return removing == 1 and f"{GUIDE} names {MODULE}, which does not exist" in said and beside == 0


def _graded(before: dict[str, str]) -> tuple[int, str]:
    """The exit code and the words of the check for a push from these files to the kept ones."""
    from scripts import module_groups

    trees = {BASE: before, HEAD: KEPT}

    def committed(_: object, revision: str) -> module_groups.Tree:
        return module_groups.Tree(frozenset(trees[revision]), trees[revision].__getitem__)

    said = io.StringIO()
    with (
        patch.object(module_groups, "_git", return_value=BASE),
        patch.object(module_groups, "faults_at", return_value=[]),
        patch.object(module_groups, "committed", committed),
        redirect_stdout(said),
    ):
        return module_groups.main(["--base", BASE]), said.getvalue()
