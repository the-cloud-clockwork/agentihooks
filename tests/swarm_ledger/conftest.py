import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"))
from scripts.swarm_ledger import ledger_core  # noqa: E402

MEMORY = Path("/dev/shm")
MEMORY_ROOM = 16 << 20


def derived_paths(path):
    return {
        "scripts.swarm_ledger.ledger_server": {"PIDFILE": path / ".server.pid", "LOGFILE": path / ".server.log"},
        "scripts.swarm_ledger.ledger_hook": {"LEDGER_DIR": path, "SESSIONS": path / ".sessions"},
    }


@pytest.fixture(scope="module")
def memory_free() -> int:
    return shutil.disk_usage(MEMORY).free if MEMORY.is_dir() else 0


@pytest.fixture(scope="module", autouse=True)
def ledger_dir(tmp_path_factory: pytest.TempPathFactory, memory_free: int) -> Iterator[Path]:
    """The ledger folder a module's tests share, in memory while MEMORY_ROOM is free there, else on the runner's disk."""
    from tests.conftest import memory_folder

    folder = memory_folder() if memory_free >= MEMORY_ROOM else nullcontext(tmp_path_factory.mktemp("ledger"))
    with folder as path, pytest.MonkeyPatch.context() as patch:
        patch.setenv("LEDGER_DIR", str(path))
        patch.setattr(ledger_core, "LEDGER_DIR", path)
        for module, values in derived_paths(path).items():
            if module in sys.modules:
                for name, value in values.items():
                    patch.setattr(sys.modules[module], name, value)
        yield path


@pytest.fixture(autouse=True)
def relay_journal():
    from scripts.swarm_ledger import storage

    journal = storage.default()
    if journal.path.exists():
        for kind, slugs in journal.held_revisions().items():
            for slug in slugs:
                journal.drop_revisions(kind, slug)


@pytest.fixture(autouse=True)
def request_metrics_journal(monkeypatch: pytest.MonkeyPatch, _ledger_exit_guard: None) -> None:
    from collections import deque

    from scripts.swarm_ledger import request_metrics

    monkeypatch.setattr(request_metrics, "SAMPLES", deque(maxlen=request_metrics.MAX_SAMPLES))
    monkeypatch.setattr(request_metrics, "PENDING", [])
    monkeypatch.setattr(request_metrics, "EVICTED_THROUGH", float("-inf"))
    monkeypatch.setattr(request_metrics, "HELD_SINCE", None)
    monkeypatch.setattr(request_metrics, "LOST", [])
    monkeypatch.setattr(request_metrics, "JOURNAL", None)
    monkeypatch.setattr(request_metrics, "APPENDED", 0)
    monkeypatch.setattr(request_metrics, "STALE", False)


@pytest.fixture(autouse=True)
def reload_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    module = sys.modules.get("scripts.swarm_ledger.ledger_server")
    if module is not None:
        monkeypatch.setattr(module, "RELOAD_RETRY", module.ReloadRetry())


@pytest.fixture
def _ledger_exit_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    owner = os.getpid()
    original_exit = os._exit

    def exit_process(code: int) -> None:
        if os.getpid() != owner:
            original_exit(code)
        raise AssertionError(f"ledger server exited the test process with status {code}")

    monkeypatch.setattr(os, "_exit", exit_process)
