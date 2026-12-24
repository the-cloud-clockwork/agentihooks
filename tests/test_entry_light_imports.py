"""The agentihooks console script: a ledger command loads only its own code before its first request, after the settings
files; every other command goes to the installer."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import entry, install

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[1]
HEAVY = (
    "cryptography",
    "importlib.metadata",
    "jsonschema",
    "jwt",
    "nats",
    "psycopg",
    "redis",
    "scripts.inbox.outbox",
    "scripts.inbox.store",
    "scripts.install",
    "scripts.profiles.bundles",
    "scripts.swarm.store",
    "scripts.swarm_ledger.api.routes",
    "scripts.swarm_ledger.api_service",
    "scripts.swarm_ledger.ledger_server",
    "scripts.swarm_v2.runtime.base",
    "scripts.tick.adapters.database_ledger",
    "scripts.tick.ports",
    "scripts.workflows",
    "yaml",
)
FIRST_REQUEST = f"""
import json, os, sys

def seen(event, args):
    if event == "socket.connect":
        print(json.dumps([str(args[1]), [name for name in {HEAVY!r} if name in sys.modules]]), flush=True)
        os._exit(0)

sys.addaudithook(seen)
from scripts import entry

sys.argv = ["agentihooks", *sys.argv[1:]]
entry.main()
"""
SETTINGS_FIRST = """
import os, sys
import scripts.swarm_ledger

scripts.swarm_ledger.run = lambda argv, prog: print(os.environ.get("LIGHT_IMPORTS_PROBE"))
from scripts import entry

sys.argv = ["agentihooks", "ledger", "serve"]
entry.main()
"""


def fresh(home: Path, code: str, *argv: str) -> str:
    """What ``code`` prints in a new interpreter whose home is ``home`` and whose settings are none of this run's."""
    kept = {
        key: value for key, value in os.environ.items() if not key.startswith(("AGENTIHOOKS_", "LEDGER_", "SWARM_"))
    }
    done = subprocess.run(
        [sys.executable, "-c", code, *argv],
        cwd=ROOT,
        env={**kept, "HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.feature("ledger-command-light-imports")
@pytest.mark.parametrize(
    "argv",
    [
        ("api", "--slug", "sw", "--as", "eng@ab-1", "comment", "tasks/t1", "A light comment"),
        ("ledger", "--slug", "sw", "get", "tasks/t1"),
        ("ledger", "--slug", "sw", "tasks", "--state", "claimed"),
    ],
    ids=["comment", "get", "tasks"],
)
def test_a_ledger_command_loads_no_heavy_module_before_its_first_request(tmp_path: Path, argv: tuple[str, ...]) -> None:
    address, loaded = json.loads(fresh(tmp_path, FIRST_REQUEST, *argv))
    assert Path(address).name == "ledger-writer.sock"
    assert loaded == []


@pytest.mark.feature("ledger-command-light-imports")
def test_a_ledger_command_reads_the_settings_files_before_its_own_code(tmp_path: Path) -> None:
    (tmp_path / ".agentihooks").mkdir()
    (tmp_path / ".agentihooks" / ".env").write_text("LIGHT_IMPORTS_PROBE=from-the-settings-file\n")
    assert fresh(tmp_path, SETTINGS_FIRST) == "from-the-settings-file\n"


@pytest.mark.feature("ledger-command-light-imports")
def test_loading_the_ledger_command_binds_no_port(tmp_path: Path) -> None:
    code = "from scripts.swarm_ledger import ledger, ports; print(sorted(ports.BOUND))"
    assert fresh(tmp_path, code) == "[]\n"


@pytest.mark.feature("ledger-command-light-imports")
@pytest.mark.parametrize("prog", ["ledger", "api"])
def test_the_entry_runs_ledger_and_api_by_their_own_invoked_name(prog: str, monkeypatch: pytest.MonkeyPatch) -> None:
    run = MagicMock(return_value=7)
    monkeypatch.setattr("scripts.swarm_ledger.run", run)
    monkeypatch.setattr(sys, "argv", ["agentihooks", prog, "subcmd"])
    with pytest.raises(SystemExit) as raised:
        entry.main()
    assert raised.value.code == 7
    run.assert_called_once_with(["subcmd"], prog=prog)


@pytest.mark.feature("ledger-command-light-imports")
@pytest.mark.parametrize("argv", [[], ["version"], ["swarm", "ledger"]], ids=["bare", "version", "swarm"])
def test_the_entry_hands_every_other_command_to_the_installer(argv: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    installer = MagicMock()
    monkeypatch.setattr(install, "main", installer)
    monkeypatch.setattr(sys, "argv", ["agentihooks", *argv])
    entry.main()
    installer.assert_called_once_with()


@pytest.mark.feature("ledger-command-light-imports")
def test_the_console_script_starts_at_the_entry() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["scripts"]["agentihooks"] == "scripts.entry:main"
