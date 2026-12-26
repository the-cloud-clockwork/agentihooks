"""Which database a stack uses when its own settings and the session that starts it name two."""

import io
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts.swarm import stack_env, stack_init
from tests.swarm.test_stack_init import Docker

URL = "AGENTIHOOKS_SWARM_DATABASE_URL"
OWN = "postgresql://ledger@throwaway/own"
GENERAL = "postgresql://ledger@shared/general"
MOVED = "postgresql://ledger@shared/moved"

pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(stack_init.shutil, "which", lambda name: f"/usr/bin/{name}")
    return tmp_path / "swarm-stack"


def bring(home: Path, address: str) -> None:
    home.mkdir(exist_ok=True)
    env_file = home / ".env"
    kept = env_file.read_text().splitlines() if env_file.exists() else []
    lines = [line for line in kept if not line.startswith(f"{URL}=")]
    env_file.write_text("\n".join([*lines, f"{URL}={address}", ""]))


def init(home: Path, general: str, *flags: str) -> str:
    """The database in the stack's settings, the same as in its client file, after an init in a session."""
    environ = {"AGENTIHOOKS_HOME": str(home.parent), URL: general}
    out = io.StringIO()
    assert stack_init.init([*flags, "--no-start"], environ, Docker(), pytest.fail, out, "demo-swarm") == 0
    assert not [address for address in (OWN, GENERAL, MOVED) if address in out.getvalue()]
    chosen = stack_env.read_env(home / ".env")[URL]
    assert stack_env.read_env(home / "client.env")[URL] == chosen
    return chosen


def seen(home: Path, session: Mapping[str, str]) -> str:
    """The session's database a Compose command of the stack still finds in its environment."""
    folder = home.parent / "bin"
    folder.mkdir(exist_ok=True)
    docker = folder / "docker"
    docker.write_text(f'#!/bin/sh\nprintf %s "${{{URL}-gone}}"\n')
    docker.chmod(0o755)
    environ = {"PATH": f"{folder}:/usr/bin:/bin", **session}
    return subprocess.run(
        stack_init.compose(home, "up"), env=environ, capture_output=True, text=True, check=True
    ).stdout


@pytest.mark.feature("stack-own-database-wins")
@pytest.mark.parametrize("flags", [(), ("--adopt",)])
def test_the_database_a_stack_brings_wins_over_the_session(home: Path, flags: tuple[str, ...]) -> None:
    bring(home, OWN)
    assert [init(home, GENERAL, *flags) for _ in range(2)] == [OWN, OWN]


@pytest.mark.feature("stack-own-database-wins")
@pytest.mark.parametrize("flags", [(), ("--adopt",)])
def test_a_stack_that_brings_none_follows_the_session_when_its_database_changes(
    home: Path, flags: tuple[str, ...]
) -> None:
    assert [init(home, general, *flags) for general in (GENERAL, MOVED)] == [GENERAL, MOVED]


@pytest.mark.feature("stack-own-database-wins")
def test_a_database_written_into_a_stack_that_held_a_copy_is_its_own(home: Path) -> None:
    init(home, GENERAL)
    bring(home, OWN)
    assert init(home, MOVED) == OWN


@pytest.mark.feature("stack-own-database-wins")
def test_a_stack_keeps_its_own_database_after_a_session_that_named_the_same(home: Path) -> None:
    bring(home, OWN)
    assert [init(home, general) for general in (OWN, GENERAL)] == [OWN, OWN]


@pytest.mark.feature("stack-own-database-wins")
@pytest.mark.parametrize("session", [GENERAL, ""])
def test_a_compose_command_of_a_stack_with_its_own_database_never_sees_the_session_one(
    home: Path, session: str
) -> None:
    bring(home, OWN)
    assert seen(home, {URL: session}) == "gone"


@pytest.mark.feature("stack-own-database-wins")
def test_a_compose_command_of_a_stack_without_its_own_database_keeps_the_session_one(home: Path) -> None:
    home.mkdir()
    assert seen(home, {URL: GENERAL}) == GENERAL
    init(home, GENERAL)
    assert seen(home, {URL: MOVED}) == MOVED
