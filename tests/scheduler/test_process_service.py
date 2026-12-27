import os
import subprocess
import sys
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.scheduler import process_service


def test_a_supervisor_that_never_starts_fails_inside_ten_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[subprocess.Popen[Any]] = []
    clock = count()

    class Stuck(subprocess.Popen[Any]):
        def __init__(self, argv: Any, **kwargs: Any) -> None:
            if argv[-1] == "supervise":
                argv = [sys.executable, "-S", "-c", "import signal; signal.pause()"]
                started.append(self)
            super().__init__(argv, **kwargs)

    monkeypatch.setattr(process_service.subprocess, "Popen", Stuck)
    monkeypatch.setattr(
        process_service, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _seconds: None)
    )
    with pytest.raises(AssertionError):
        process_service.start_scheduler({**os.environ, "HOME": str(tmp_path)})
    assert next(clock) == 11
    assert started[0].returncode is not None
