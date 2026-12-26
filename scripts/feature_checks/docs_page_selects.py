"""Live check that a changed public page selects the public docs name check, and nothing else does."""

from pathlib import Path
from tempfile import TemporaryDirectory

CHECK = "tests/test_docs_sanity.py"
PAGE = "docs/page.md"
OTHER = "profiles/page.md"


def selected() -> bool:
    """Whether a pull request and a dev round both take the check for a changed public page and neither for another."""
    from scripts import ci_select

    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / CHECK).parent.mkdir()
        (root / CHECK).write_text("import os\n")
        return (
            ci_select.decide(root, [PAGE], {}, 1) == ("selected", [[CHECK]])
            and ci_select.short_tests(root, [PAGE], False, None, False) == {CHECK}
            and ci_select.decide(root, [OTHER], {}, 1) == ("none", [])
            and ci_select.short_tests(root, [OTHER], False, None, False) == set()
        )
