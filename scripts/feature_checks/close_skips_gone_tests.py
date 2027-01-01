"""Live check that the close of a fix asks no run of a test its own commits added and took out again, and still asks one
of a test that stands or stood on dev before, asked of the installed close with GitHub answered from memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close

GONE = "tests/test_gone.py"
FIRST = "d" * 40


def holds() -> bool:
    """Whether the gone test is asked for only when it stood before the task, stands at the landed commit, or GitHub did
    not list the whole commit, and the test beside it is asked for all the same."""
    unproven = _refusal(log="")
    kept = [_refusal(first="modified"), _refusal(stands=True)]
    return (
        _refusal() == ""
        and tests_only_close.TEST in unproven
        and GONE not in unproven
        and all(GONE in refusal for refusal in kept)
        and bool(_refusal(cut=True))
    )


def _refusal(first: str = "added", stands: bool = False, cut: bool = False, log: str = tests_only_close.RAN) -> str:
    """Why the close is refused when the first own commit did ``first`` to the test the landed one removed."""
    github = tests_only_close.github
    own = {"sha": FIRST, "commit": {"message": f"Measure, task {tests_only_close.TASK}"}}

    def read(path: str, changed: str, runtime: str) -> Any:
        if path.startswith("repos/o/r/commits?"):
            return [*tests_only_close.COMMITS, own]
        if path.startswith(f"repos/o/r/commits/{FIRST}?"):
            return {"files": [{"filename": GONE, "status": first}]}
        if path.startswith(f"repos/o/r/commits/{tests_only_close.LANDED}?"):
            return {"files": [{"filename": changed}, {"filename": GONE, "status": "removed"}]}
        if "/git/trees/" in path:
            return {"truncated": cut, "tree": [{"path": GONE, "type": "blob"}] if stands else []}
        return github(path, changed, runtime)

    with patch.object(tests_only_close, "github", read):
        return tests_only_close.refusal(tests_only_close.TEST, log=log)
