"""The start of a ledger command: with the bytecode of its modules kept it compiles none of them, and the live check names
what a build without it compiles at every start."""

import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import hive_image_claude, ledger_bytecode, ledger_light_imports
from scripts.swarm import fresh_proof
from scripts.swarm.lab_start_check import CannotTell
from tests.socket_home import socket_home as socket_home

pytestmark = [pytest.mark.unit]

Start = Callable[..., str]


def starting(folder: Path, *, kept: bool) -> Start:
    """The check's start of a command with its bytecode read from ``folder``, filled by an earlier start when ``kept``
    and never written otherwise."""

    def start(home: Path, code: str, *argv: str) -> str:
        with patch.dict(os.environ, {"PYTHONPYCACHEPREFIX": str(folder)}):
            os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
            if kept:
                ledger_light_imports.fresh(home, code, *argv)
            else:
                os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
            return ledger_light_imports.fresh(home, code, *argv)

    return start


@pytest.fixture
def worker_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "versions.lock"
    lock.write_text("{}")
    monkeypatch.setattr(hive_image_claude, "LOCK", lock)


@pytest.mark.feature("ledger-start-from-bytecode")
@pytest.mark.usefixtures("worker_image")
def test_a_command_whose_bytecode_is_kept_compiles_no_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, socket_home: Path
) -> None:
    monkeypatch.setattr(ledger_bytecode, "fresh", starting(tmp_path / "kept", kept=True))
    assert ledger_bytecode.compiled(socket_home) == []
    assert fresh_proof.CHECKS["ledger-start-from-bytecode"]() is True


@pytest.mark.feature("ledger-start-from-bytecode")
@pytest.mark.usefixtures("worker_image")
def test_a_command_without_bytecode_fails_the_check_and_names_the_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, socket_home: Path
) -> None:
    monkeypatch.setattr(ledger_bytecode, "fresh", starting(tmp_path / "none", kept=False))
    names = {Path(source).name for source in ledger_bytecode.compiled(socket_home)}
    assert {"argparse.py", "ledger.py", "writer_client.py"} <= names
    assert fresh_proof.CHECKS["ledger-start-from-bytecode"]() is False


@pytest.mark.feature("ledger-start-from-bytecode")
def test_a_machine_that_runs_no_worker_image_cannot_tell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hive_image_claude, "LOCK", tmp_path / "none.lock")
    with pytest.raises(CannotTell):
        fresh_proof.CHECKS["ledger-start-from-bytecode"]()
