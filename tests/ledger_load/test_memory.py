import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from tests.ledger_load import gate, memory


@pytest.mark.parametrize("problems", [[], ["write latency breach"]])
def test_paired_load_uses_memory_storage_and_preserves_its_result_and_server_log(monkeypatch, tmp_path, problems):
    folders = []

    def run(folder):
        folders.append(folder)
        assert folder.is_relative_to(Path("/dev/shm"))
        (folder / "server.log").write_text("server measurement\n")
        return problems, 0.3

    def command():
        assert gate.run(tmp_path) == (problems, 0.3)
        return 17

    monkeypatch.setattr(gate, "stop_server", lambda process: None)
    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate, "main", command)
    assert memory.main() == 17
    assert (tmp_path / "server.log").read_text() == "server measurement\n"
    assert not folders[0].exists()


@pytest.mark.feature("ledger-load-server-resources")
@pytest.mark.parametrize("log", ["server failed\n", None])
def test_paired_load_keeps_the_server_log_and_removes_storage_when_the_run_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log: str | None
) -> None:
    folders: list[Path] = []

    def run(folder: Path) -> tuple[list[str], float | None]:
        folders.append(folder)
        if log is not None:
            (folder / "server.log").write_text(log)
            (folder / "server-read.log").write_text("reader failed\n")
        raise RuntimeError("server exited")

    monkeypatch.setattr(gate, "stop_server", lambda process: None)
    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate, "main", lambda: gate.run(tmp_path))
    with pytest.raises(RuntimeError, match="server exited"):
        memory.main()
    if log is not None:
        assert (tmp_path / "server.log").read_text() == log
        assert (tmp_path / "server-read.log").read_text() == "reader failed\n"
    assert not folders[0].exists()


@pytest.mark.feature("ledger-load-memory-store")
def test_a_server_that_died_during_the_run_is_still_stopped_by_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: list[subprocess.Popen[bytes]] = []
    server = subprocess.Popen([sys.executable, "-c", ""])
    server.wait(timeout=30)

    def command() -> int:
        gate.stop_server(server)
        return 0

    monkeypatch.setattr(gate, "stop_server", stopped.append)
    monkeypatch.setattr(gate, "run", gate.run)
    monkeypatch.setattr(gate, "main", command)
    assert memory.main() == 0
    assert stopped == [server]


@pytest.mark.feature("ledger-load-memory-store")
def test_a_ledger_is_built_on_disk_and_only_its_finished_copy_reaches_the_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held: list[sqlite3.Connection] = []
    copies: list[tuple[list[str], list[tuple[str]]]] = []

    def store(folder: Path, doc: dict[str, str]) -> str:
        assert not folder.is_relative_to(Path("/dev/shm"))
        held.append(sqlite3.connect(folder / gate.DATABASE))
        held[0].execute("PRAGMA journal_mode=WAL")
        held[0].execute("CREATE TABLE ledger (title TEXT)")
        held[0].execute("INSERT INTO ledger VALUES (?)", (doc["title"],))
        held[0].commit()
        assert (folder / f"{gate.DATABASE}-wal").stat().st_size
        return "token"

    def run(folder: Path) -> tuple[list[str], float | None]:
        assert folder.is_relative_to(Path("/dev/shm"))
        assert gate.store(folder, {"title": "still in the write log"}) == "token"
        files = sorted(path.name for path in folder.iterdir())
        with closing(sqlite3.connect(folder / gate.DATABASE)) as copy:
            copies.append((files, copy.execute("SELECT title FROM ledger").fetchall()))
        return [], 0.3

    monkeypatch.setattr(gate, "stop_server", lambda process: None)
    monkeypatch.setattr(gate, "store", store)
    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate, "main", lambda: len(gate.run(tmp_path)[0]))
    try:
        assert memory.main() == 0
    finally:
        for connection in held:
            connection.close()
    assert copies == [([gate.DATABASE], [("still in the write log",)])]
    assert gate.store is store


@pytest.mark.feature("ledger-load-server-resources")
def test_paired_load_preserves_both_logs_when_a_write_breach_repeats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs: list[Path] = []

    def run(folder: Path) -> tuple[list[str], float]:
        runs.append(folder)
        (folder / "server.log").write_text(f"measure {len(runs)}")
        (folder / "server-read.log").write_text(f"reader measure {len(runs)}")
        return (["write p95 3.0s exceeds 2.0s"], 3.0) if len(runs) == 1 else ([], 0.2)

    monkeypatch.setattr(gate, "stop_server", lambda process: None)
    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate, "main", lambda: int(bool(gate.measured(tmp_path))))
    assert memory.main() == 0
    assert (tmp_path / "server.log").read_text() == "measure 1"
    assert (tmp_path / "repeat" / "server.log").read_text() == "measure 2"
    assert (tmp_path / "server-read.log").read_text() == "reader measure 1"
    assert (tmp_path / "repeat" / "server-read.log").read_text() == "reader measure 2"
    assert len(set(runs)) == 2
    assert all(not folder.exists() for folder in runs)


@pytest.mark.feature("ledger-load-server-resources")
def test_paired_load_keeps_the_log_of_every_ledger_server_and_no_other_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "evidence"
    logs = {"server.log": "api service measurement\n", "server-read.log": "read only ledger server measurement\n"}

    def run(folder: Path) -> tuple[list[str], float]:
        for name, text in logs.items():
            (folder / name).write_text(text)
        (folder / gate.DATABASE).write_text("ledger database")
        return [], 0.3

    monkeypatch.setattr(gate, "stop_server", lambda process: None)
    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate, "main", lambda: len(gate.run(output)[0]))
    assert memory.main() == 0
    assert {path.name: path.read_text() for path in output.iterdir()} == logs
