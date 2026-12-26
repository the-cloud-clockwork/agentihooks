"""Live check that the CI lab names why it grades a head without mutation units and gives a head whose manifest arrives
late its units, asked of the installed expander over a made up head."""

import io
from collections.abc import Callable, Sequence
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from unittest.mock import MagicMock, patch

REPO = "https://github.com/probe/probe"
HEAD = "a" * 40
BASE = "c" * 40
WAIT_S = 10.0

Search = Callable[[str, Sequence[str]], tuple[str, bytes] | None]


def _graded(search: Search, released: Event) -> tuple[bool, list[str], str]:
    """Return whether the head was held while its manifest was searched, the jobs it then got and what was printed."""
    from scripts.ci_lab import mutation_build, scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.units import Priority, Unit

    request = GradeRequest(REPO, HEAD, BASE, Priority.PULL_REQUEST, "probe", False)
    units = ([Unit("stats", "1", ())], [Unit("mutant", "2", ())])
    printed = io.StringIO()
    with TemporaryDirectory() as folder, redirect_stdout(printed):
        root = Path(folder)
        stored = scheduler.StoredManifests(LocalObjects(root), search=search)
        expander: Any = scheduler.MirrorExpander(root, root, MagicMock(), stored, MagicMock())
        expander.builds = mutation_build.Builds(beside=True)
        with (
            patch.object(expander, "_git", return_value=BASE),
            patch.object(expander, "_checkout", return_value=nullcontext(root)),
            patch.object(mutation_build, "units_apart", return_value=units),
        ):
            held = 0
            asks = (
                lambda: expander._pulled_mutation(MagicMock(), request, {}, BASE),
                lambda: expander.builds.wait(request),
            )
            for ask in asks:
                try:
                    ask()
                except mutation_build.Preparing:
                    held += 1
            released.set()
            expander.builds.pool.submit(bool).result(WAIT_S)
            return held == 2, sorted(expander.builds.found(request) or {}), printed.getvalue()


def _answers(answer: tuple[str, bytes] | Exception | None) -> tuple[bool, list[str], str]:
    released = Event()

    def search(_slug: str, _commits: Sequence[str]) -> tuple[str, bytes] | None:
        released.wait(WAIT_S)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return _graded(search, released)


def named() -> bool:
    """Whether a head without a manifest and one GitHub refused are logged with their cause, while a head whose
    manifest arrives late is held for it and gets its units with nothing logged."""
    from scripts.ci_lab.manifests import FetchRefused

    line = f"no mutation units for {HEAD} against {BASE}: "
    return (
        _answers(None) == (True, [], f"{line}ValueError: no dependency manifest at or before {BASE}\n")
        and _answers(FetchRefused("probe")) == (True, [], f"{line}FetchRefused: probe\n")
        and _answers((BASE, b"{}")) == (True, ["mutation", "mutation-stats"], "")
    )
