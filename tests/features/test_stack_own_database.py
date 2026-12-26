"""A stack started from a session that names a general database: where the ledger of its swarm is written, on two
throwaway databases of the real Postgres service and with the address Docker Compose itself hands the stack."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import psycopg2
import pytest

from scripts.swarm_ledger.repository import postgres
from tests.features.conftest import CONTENT, ROOT

SLUG = "throwaway-swarm"
SHELL = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
COMMAND_S = 120
RENDER_INSTEAD_OF_START = """#!/usr/bin/env bash
set -euo pipefail
given=()
for word in "$@"; do
  if [[ "$word" == up ]]; then
    exec {docker} "${{given[@]}}" config --format json >{rendered}
  fi
  given+=("$word")
done
exec {docker} "$@"
"""


def _statement(address: str, statement: str) -> None:
    admin = psycopg2.connect(address)
    admin.autocommit = True
    with closing(admin), admin.cursor() as cursor:
        cursor.execute(statement)


@pytest.fixture
def databases() -> Iterator[tuple[str, str]]:
    """The general database of the session and the one the test swarm brings, both empty."""
    service = postgres.url(os.environ)
    assert service, f"{postgres.URL} must name the Postgres service"
    names = [f"{kind}_{uuid.uuid4().hex[:12]}" for kind in ("general", "own")]
    for name in names:
        _statement(service, f"CREATE DATABASE {name}")
    general, own = (f"{service.rsplit('/', 1)[0]}/{name}" for name in names)
    try:
        yield general, own
    finally:
        for name in names:
            _statement(service, f"DROP DATABASE {name} WITH (FORCE)")


def _written(home: Path, general: str) -> str:
    """Run swarm init in a session that names the general database and write a ledger where the stack's api would."""
    real, folder, rendered = shutil.which("docker"), home / "bin", home / "rendered.json"
    assert real
    folder.mkdir()
    docker = folder / "docker"
    docker.write_text(RENDER_INSTEAD_OF_START.format(docker=shlex.quote(real), rendered=shlex.quote(str(rendered))))
    docker.chmod(0o755)
    environ = {name: os.environ[name] for name in SHELL if name in os.environ}
    environ |= {"AGENTIHOOKS_HOME": str(home), "PYTHONPATH": str(ROOT), postgres.URL: general}
    environ["PATH"] = f"{folder}:{environ['PATH']}"
    command = [sys.executable, "-m", "scripts.entry", "swarm", "init", SLUG]
    done = subprocess.run(command, env=environ, cwd=home, capture_output=True, text=True, timeout=COMMAND_S)
    said = done.stdout + done.stderr
    assert rendered.is_file(), said
    services = json.loads(rendered.read_text())["services"]
    given = {services[name]["environment"][postgres.URL] for name in ("swarm", "api", "controller")}
    assert len(given) == 1
    address = postgres.url({postgres.URL: given.pop()})
    assert address
    repository = postgres.PostgresLedgerRepository(address)
    repository.migrate()
    assert repository.create(SLUG, CONTENT, "swarm")
    assert general not in said
    return said


def _holds(address: str) -> bool:
    repository = postgres.PostgresLedgerRepository(address)
    repository.migrate()
    return repository.exists(SLUG)


@pytest.mark.feature("stack-own-database-wins")
def test_a_swarm_that_brings_its_own_database_never_writes_into_the_general_one(
    databases: tuple[str, str], tmp_path: Path
) -> None:
    general, own = databases
    settings = tmp_path / "swarm-stack" / ".env"
    settings.parent.mkdir()
    settings.write_text(f"{postgres.URL}={own}\n")
    assert own not in _written(tmp_path, general)
    assert (_holds(general), _holds(own)) == (False, True)


@pytest.mark.feature("stack-own-database-wins")
def test_a_swarm_that_brings_no_database_writes_into_the_general_one(
    databases: tuple[str, str], tmp_path: Path
) -> None:
    general, own = databases
    _written(tmp_path, general)
    assert (_holds(general), _holds(own)) == (True, False)
