"""Live check that the CI lab keeps repeated outside notes once and lets the tests they name share one list, asked of
the installed code over notes held in memory."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

FOLDER = "notes"
TESTS = ("tests/test_a.py::test_a", "tests/test_b.py::test_b")
OUTSIDE = ["docs/one.md", "docs/two.md"]


def once() -> bool:
    """Whether two notes with the same files are kept as one group and both tests hold the same list of them."""
    from scripts.ci_lab import manifest_cache, memory_trace

    stored = {test: json.dumps({"tests": [test], "outside": OUTSIDE}).encode() for test in TESTS}

    def keys(_: str) -> list[str]:
        return list(stored)

    objects: Any = SimpleNamespace(keys=keys, read=stored.__getitem__)
    kept = manifest_cache.Notes()
    with patch.object(memory_trace, "note"):
        found = kept(objects, {"commit": "a", "tests": {test: {} for test in TESTS}}, FOLDER)
    first, second = (found["tests"][test]["outside"] for test in TESTS)
    groups: dict[str, Any] = getattr(kept, "groups", {})
    return first == OUTSIDE and first is second and len(groups.get(FOLDER, ())) == 1
