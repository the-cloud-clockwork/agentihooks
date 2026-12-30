"""The agentihooks console script: a ledger command loads only its own code before its first request, after the settings
files; every other command goes to the installer."""

import sys
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import entry, install
from scripts.feature_checks import ledger_light_imports
from scripts.feature_checks.ledger_light_imports import fresh
from scripts.swarm import fresh_proof
from tests.socket_home import socket_home as socket_home

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[1]
LOADED = "if name in sys.modules]"
MUTMUT_LOADS = "importlib.metadata"
SETTINGS_FIRST = """
import os, sys
import scripts.swarm_ledger

scripts.swarm_ledger.run = lambda argv, prog: print(os.environ.get("LIGHT_IMPORTS_PROBE"))
from scripts import entry

sys.argv = ["agentihooks", "ledger", "serve"]
entry.main()
"""


def past_mutmut(first_request: str) -> str:
    """The check's code, not counting the module a mutated copy loads through mutmut."""
    assert first_request.count(LOADED) == 1
    uncounted = f"if name in sys.modules and (name != {MUTMUT_LOADS!r} or 'mutmut' not in sys.modules)]"
    return first_request.replace(LOADED, uncounted)


@pytest.fixture(autouse=True)
def uncounted_mutmut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_light_imports, "FIRST_REQUEST", past_mutmut(ledger_light_imports.FIRST_REQUEST))


@pytest.mark.feature("ledger-command-light-imports")
@pytest.mark.parametrize("command", ledger_light_imports.COMMANDS)
def test_a_ledger_command_loads_no_heavy_module_before_its_first_request(socket_home: Path, command: str) -> None:
    assert ledger_light_imports.first_request(socket_home, command) == ("ledger-writer.sock", [])


@pytest.mark.feature("lab-private-test-fixtures")
def test_a_long_pytest_folder_keeps_the_ledger_probe_socket_reachable(socket_home: Path) -> None:
    assert ledger_light_imports.first_request(socket_home, "comment") == ("ledger-writer.sock", [])
    assert len(str(socket_home / ".agentihooks" / "ledger-writer.sock").encode()) < 108


@pytest.mark.feature("ledger-command-light-imports")
def test_the_registered_check_fails_once_a_command_loads_a_heavy_module(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["ledger-light-imports"]
    assert check()
    heavier = ledger_light_imports.FIRST_REQUEST.replace(
        "from scripts import entry", "from scripts import entry, install"
    )
    monkeypatch.setattr(ledger_light_imports, "FIRST_REQUEST", heavier)
    assert not check()


@pytest.mark.feature("ledger-command-light-imports")
@pytest.mark.parametrize("found", [[], ["yaml"]], ids=["alone", "beside-another"])
def test_only_the_module_mutmut_loads_is_not_counted(
    found: list[str], socket_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    imports = "".join(f"import {name}\n" for name in ["mutmut.mutation.trampoline", *found])
    code = ledger_light_imports.FIRST_REQUEST.replace(
        "from scripts import entry", f"{imports}from scripts import entry"
    )
    monkeypatch.setattr(ledger_light_imports, "FIRST_REQUEST", code)
    assert ledger_light_imports.first_request(socket_home, "comment") == (ledger_light_imports.SOCKET, found)


@pytest.mark.feature("ledger-command-light-imports")
def test_without_mutmut_that_module_is_still_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = ledger_light_imports.FIRST_REQUEST.replace("from scripts import entry", f"import socket, {MUTMUT_LOADS}")
    code = code.replace("entry.main()", "socket.socket(socket.AF_UNIX).connect('unmutated.sock')")
    monkeypatch.setattr(ledger_light_imports, "FIRST_REQUEST", code)
    assert ledger_light_imports.first_request(tmp_path, "comment") == ("unmutated.sock", [MUTMUT_LOADS])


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
