import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts.feature_checks.registered import spent_folders_rotate
from scripts.gates import spent_files

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-count-files-leave")
def test_the_registered_check_proves_rotation_and_cursor_before_ledger_reads() -> None:
    assert spent_folders_rotate.check()


@pytest.mark.feature("gate-count-files-leave")
def test_the_check_answers_the_same_when_its_folders_take_long_to_make(monkeypatch: pytest.MonkeyPatch) -> None:
    started = time.time() - spent_files.EVERY_S
    monkeypatch.setattr(spent_folders_rotate, "time", SimpleNamespace(time=lambda: started))
    assert spent_folders_rotate.check()


@pytest.mark.feature("gate-count-files-leave")
def test_the_check_refuses_a_window_that_keeps_asking_the_first_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    clean = spent_files.clean

    def pinned(slug: str, now: float) -> None:
        mark = spent_files.log.gates_dir(slug) / spent_files.MARK
        mark.write_text("", encoding="utf-8")
        old = now - spent_files.EVERY_S - 1
        os.utime(mark, (old, old))
        clean(slug, now)

    monkeypatch.setattr(spent_files, "clean", pinned)
    assert not spent_folders_rotate.check()


@pytest.mark.feature("gate-count-files-leave")
def test_the_check_refuses_a_cursor_written_after_the_ledger_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    clean = spent_files.clean
    write = Path.write_text

    def delayed(slug: str, now: float) -> None:
        pending: list[tuple[Path, str]] = []

        def keep(path: Path, text: str, encoding: str = "utf-8") -> int:
            if path.name == spent_files.MARK:
                pending.append((path, text))
                return len(text)
            return write(path, text, encoding=encoding)

        try:
            with patch.object(Path, "write_text", keep):
                clean(slug, now)
        finally:
            for path, text in pending:
                write(path, text, encoding="utf-8")

    monkeypatch.setattr(spent_files, "clean", delayed)
    assert not spent_folders_rotate.check()
