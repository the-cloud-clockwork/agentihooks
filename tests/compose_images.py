"""Pulls the images of the ledger compose file in each test process after collection, outside every test's time limit.

A test module asks for them by naming this plugin in ``pytest_plugins`` and using the ``compose_images`` fixture."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "deploy/compose/ledger.yaml"
PULL_LIMIT_S = 180
FAULT = pytest.StashKey[str]()


def pull() -> str:
    """Pull every image this machine lacks and return what went wrong, or an empty text."""
    command = ["docker", "compose", "-f", str(COMPOSE_FILE), "pull", "--quiet", "--policy", "missing"]
    environ = {**os.environ, "LEDGER_CODE": str(ROOT), "LEDGER_DIR": str(ROOT)}
    try:
        done = subprocess.run(command, env=environ, capture_output=True, text=True, timeout=PULL_LIMIT_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    return f"exit {done.returncode}: {done.stderr}" if done.returncode else ""


def pytest_collection_finish(session: pytest.Session) -> None:
    asked = any("compose_images" in getattr(item, "fixturenames", ()) for item in session.items)
    if asked and not session.config.option.collectonly:
        session.config.stash[FAULT] = pull()


@pytest.fixture
def compose_images(pytestconfig: pytest.Config) -> None:
    """Fail the test when the images could not be pulled."""
    fault = pytestconfig.stash.get(FAULT, "")
    assert not fault, f"The images of {COMPOSE_FILE.name} were not pulled: {fault}"
