"""Live check that the installed image cleanup keeps a hive image of 44 days and a pinned one, lists one of 46 days and
deletes at most 400 of a longer list. A made up registry answers, so nothing is read from GitHub or deleted there."""

import io
import json
import os
from collections.abc import Callable
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts import ci_image_cleanup as cleanup

PACKAGE = "agentihooks-hive-worker"
LIMIT = 400
YOUNG, PINNED, OLD = 1, 2, 3
AGES = {YOUNG: 44, PINNED: 60, OLD: 46} | dict.fromkeys(range(OLD + 1, OLD + 1 + LIMIT), 50)


def _digest(number: int) -> str:
    return f"sha256:{number:064x}"


class _Registry(cleanup.Packages):
    def __init__(self, now: datetime) -> None:
        super().__init__("", "")
        self.now = now
        self.deleted: list[str] = []

    def versions(self, package: str) -> list[cleanup.Version]:
        return [
            cleanup.Version(number, _digest(number), (), self.now - timedelta(days=days))
            for number, days in AGES.items()
        ]

    def registry(self, package: str) -> Callable[[str], dict[str, Any]]:
        def read(path: str) -> dict[str, Any]:
            return {"tags": []}

        return read

    def delete(self, package: str, version: cleanup.Version) -> bool:
        self.deleted.append(version.digest)
        return True


def holds() -> bool:
    now = datetime.now(UTC)
    registry = _Registry(now)
    ran = [{"from": (now - timedelta(days=16)).isoformat(), "to": now.isoformat(), "digests": [_digest(0)]}]
    settings = {"READ_TOKEN": "", "GITHUB_TOKEN": "", "GITHUB_STEP_SUMMARY": ""}
    with TemporaryDirectory() as folder:
        (Path(folder) / "values.yaml").write_text(f"image: made-up@{_digest(PINNED)}\n")
        report = Path(folder) / "report.json"
        with (
            patch.dict(os.environ, settings),
            patch.multiple(cleanup, PACKAGES=(PACKAGE,), running_lists=lambda _: ran, Packages=lambda *_: registry),
            redirect_stdout(io.StringIO()),
        ):
            ended = cleanup.main(["--root", folder, "--report", str(report), "--apply"])
        listed = set(json.loads(report.read_text())["delete"].get(PACKAGE, []))
    wanted = {_digest(number) for number in AGES} - {_digest(YOUNG), _digest(PINNED)}
    return ended == 0 and listed == wanted and len(registry.deleted) == LIMIT and listed.issuperset(registry.deleted)
