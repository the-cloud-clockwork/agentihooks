"""A ledger folder a process chose itself keeps its own store when only the home settings files name the shared database.

Every case runs in a child process with a temporary home. The made up shared database is a local listener that counts
who connects, so a store that swallows its connection error still fails the case.
"""

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.swarm_ledger import storage
from scripts.swarm_ledger.repository import postgres

ROOT = Path(__file__).resolve().parents[2]
CONTENT = {"title": "Scratch", "overview": "o", "sources": [], "phases": [{"title": "One", "description": "d"}]}
DIRECT = f"""
from hooks import config
from scripts.swarm_ledger import new_ledger

new_ledger.create("scratch-direct", {CONTENT!r})
"""
CHOSEN = """
import json

from hooks.connectors import host
from scripts.swarm_ledger import storage

seen = [storage.shared()]
host.reload_settings(force=True)
print(json.dumps([*seen, storage.shared()]))
"""


class SharedDatabase:
    def __init__(self) -> None:
        self.connections = 0
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.address = f"postgresql://ledger@127.0.0.1:{self.socket.getsockname()[1]}/ledger"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.socket.accept()
            except OSError:
                return
            self.connections += 1
            client.close()


@pytest.fixture
def database() -> Iterator[SharedDatabase]:
    found = SharedDatabase()
    yield found
    found.socket.close()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    (folder / ".agentihooks").mkdir(parents=True)
    return folder


def settings(home: Path, **values: str) -> None:
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    (home / ".agentihooks" / "session.env").write_text(lines)


def child(home: Path, *args: str, **values: str) -> subprocess.CompletedProcess[str]:
    dropped = ("AGENTIHOOKS_", "LEDGER_", "SWARM_", "COV_CORE_", "PYTEST_")
    env = {key: value for key, value in os.environ.items() if not key.startswith(dropped)}
    env |= {"HOME": str(home), "PYTHONPATH": str(ROOT), "LEDGER_PORT": "1", **values}
    return subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.feature("scratch-ledger-home-settings-skip-shared-database")
def test_the_ledger_command_with_the_address_removed_writes_only_to_its_folder(
    home: Path, tmp_path: Path, database: SharedDatabase
) -> None:
    settings(home, **{postgres.URL: database.address})
    folder, content, plan = tmp_path / "ledger", tmp_path / "content.json", tmp_path / "scratch-plan.md"
    folder.mkdir()
    content.write_text(json.dumps(CONTENT))
    plan.write_text("plan")
    command = ["-m", "scripts.install", "ledger", "new", "--content", str(content), "--plan", str(plan)]
    run = child(home, *command, "--date", "2026-12-24", "--as", "tester", LEDGER_DIR=str(folder))
    assert database.connections == 0, run.stderr
    assert run.returncode == 0, run.stdout + run.stderr
    assert storage.read_slugs(folder) == ["scratch-plan-2026-12-24"]


@pytest.mark.feature("scratch-ledger-home-settings-skip-shared-database")
def test_a_script_of_a_swarm_session_with_the_address_removed_creates_only_in_its_folder(
    home: Path, tmp_path: Path, database: SharedDatabase
) -> None:
    settings(home, **{postgres.URL: database.address})
    folder = tmp_path / "ledger"
    folder.mkdir()
    run = child(home, "-c", DIRECT, LEDGER_DIR=str(folder), AGENTIHOOKS_SWARM="sw")
    assert database.connections == 0, run.stderr
    assert run.returncode == 0, run.stdout + run.stderr
    assert storage.read_slugs(folder) == ["scratch-direct"]


@pytest.mark.feature("scratch-ledger-home-settings-skip-shared-database")
@pytest.mark.parametrize(
    ("filed", "exported", "kept"),
    [
        ({}, {"LEDGER_DIR": "/data"}, False),
        ({}, {"LEDGER_DIR": "/data", postgres.SCRATCH_SHARED: "1"}, True),
        ({}, {"LEDGER_DIR": "/data", postgres.URL: "ADDRESS"}, True),
        ({}, {"LEDGER_DIR": "/data", postgres.URL: "ADDRESS", "AGENTIHOOKS_SWARM": "sw"}, True),
        ({}, {"LEDGER_DIR": "~/development-ledger"}, True),
        ({}, {"LEDGER_DIR": ""}, True),
        ({}, {"AGENTIHOOKS_SWARM": "sw"}, True),
        ({"LEDGER_DIR": "/data"}, {}, True),
    ],
    ids=["chosen", "asked", "service", "given-session", "shared-folder", "empty-folder", "session", "filed-folder"],
)
def test_only_a_folder_the_process_chose_leaves_the_filed_address_out(
    home: Path, database: SharedDatabase, filed: dict[str, str], exported: dict[str, str], kept: bool
) -> None:
    settings(home, **{postgres.URL: database.address}, **filed)
    given = {key: value.replace("ADDRESS", database.address) for key, value in exported.items()}
    run = child(home, "-c", CHOSEN, **given)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.splitlines()[-1]) == [database.address if kept else None] * 2


@pytest.mark.feature("scratch-ledger-home-settings-skip-shared-database")
def test_a_reload_drops_the_filed_address_once_the_process_chose_a_folder(home: Path, database: SharedDatabase) -> None:
    settings(home, **{postgres.URL: database.address})
    script = "import os\n" + CHOSEN.replace("host.reload", 'os.environ["LEDGER_DIR"] = "/data"\nhost.reload')
    run = child(home, "-c", script)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.splitlines()[-1]) == [database.address, None]


@pytest.mark.feature("scratch-ledger-home-settings-skip-shared-database")
def test_a_script_given_the_address_itself_reaches_the_shared_database(
    home: Path, tmp_path: Path, database: SharedDatabase
) -> None:
    run = child(home, "-c", DIRECT, LEDGER_DIR=str(tmp_path), **{postgres.URL: database.address})
    assert run.returncode != 0
    assert database.connections > 0, run.stderr
    assert storage.read_slugs(tmp_path) == []
