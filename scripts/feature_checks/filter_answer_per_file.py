"""Live check that a kept filter answer holds only for the file it was judged for, asked of the installed filter code
with a stand in decision and a home of its own."""

import os
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

FILTER = """intent: user facing text names no internal ids
action: flag
finders:
  - regex: 'task [a-z]+[0-9]+'
    reason: names a task id
"""
EXEMPT, REFUSED = "/repo/log.py", "/repo/page.py"
LIFETIME = "AGENTIHOOKS_FILTER_CACHE_TTL_S"


def _judged(order: tuple[str, str]) -> bool:
    from hooks.filters import runner

    ask = cast(Any, runner).run
    asked: list[str] = []

    def decide(state: Mapping[str, Any], questions: Mapping[str, Any], **options: object) -> SimpleNamespace:
        asked.append(state["path"])
        score = float(state["path"] == REFUSED)
        return SimpleNamespace(answers={name: SimpleNamespace(noul=score) for name in questions})

    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.decide", decide),
        patch("hooks.common.log"),
        patch.dict(os.environ),
    ):
        os.environ.pop(LIFETIME, None)
        body = Path(folder) / "pre-write-ids.filter.yaml"
        body.write_text(FILTER)
        entry = {"path": str(body), "file": body.name}

        def flagged(path: str) -> bool:
            written = {"file_path": path, "content": "waiting on task flt1"}
            payload = {"session_id": "probe", "tool_name": "Write", "tool_input": written, "cwd": folder}
            return bool(ask(entry, "pre", payload)["stdout"])

        found = [flagged(path) for path in order * 2]
    return asked == list(order) and found == [path == REFUSED for path in order * 2]


def judged_per_file() -> bool:
    """Whether the same text in two files is judged once for each, whichever comes first, and each keeps its answer."""
    return _judged((EXEMPT, REFUSED)) and _judged((REFUSED, EXEMPT))
