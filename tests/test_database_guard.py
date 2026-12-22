import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATABASE = "AGENTIHOOKS_SWARM_DATABASE_URL"
ADDRESS = "postgresql://ledger@database.invalid/ledger"
REFUSAL = "a test reached for a database that is not on this machine"
SCOPES = """
import os

import pytest

from hooks import config
from scripts.swarm_ledger import ledger_link, storage


def reached():
    return storage.shared(), ledger_link.remote(), os.environ.get("AGENTIHOOKS_SWARM")


SEEN = {"collection": reached()}


@pytest.fixture(scope="session")
def session_scope():
    SEEN["session"] = reached()


@pytest.fixture(scope="module")
def module_scope(session_scope):
    SEEN["module"] = reached()


def test_no_scope_sees_the_shared_ledger(module_scope):
    assert config.AGENTIHOOKS_HOME
    assert SEEN == dict.fromkeys(("collection", "session", "module"), (None, False, None))
    assert not {"LEDGER_URL", "SWARM_URL"} & os.environ.keys()
"""
PLANTED = f"""
import psycopg2


def test_connects():
    psycopg2.connect({ADDRESS!r})


def test_hides_its_connection():
    try:
        psycopg2.connect(host="database.invalid", dbname="ledger", connect_timeout=1)
    except Exception:
        pass
"""


def pytest_run(home: Path, *args: str, **settings: str) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "PYTEST_"))}
    env |= {"HOME": str(home), "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "scripts"))), **settings}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(ROOT), *args]
    return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def planted(folder: Path, source: str) -> tuple[str, ...]:
    (folder / "conftest.py").write_text((ROOT / "tests" / "conftest.py").read_text())
    (folder / "test_planted.py").write_text(source)
    return "--confcutdir", str(folder), str(folder)


@pytest.mark.feature("tests-never-reach-the-shared-database")
@pytest.mark.parametrize("workers", ["0", "1"])
@pytest.mark.parametrize("name", [DATABASE, "LEDGER_URL", "SWARM_URL"])
def test_the_address_of_an_agent_session_reaches_no_scope_of_a_test_run(
    tmp_path: Path, name: str, workers: str
) -> None:
    home, suite = tmp_path / "home", tmp_path / "suite"
    (home / ".agentihooks").mkdir(parents=True)
    suite.mkdir()
    (home / ".agentihooks" / "session.env").write_text(f"{name}={ADDRESS}\n")
    run = pytest_run(home, "-n", workers, *planted(suite, SCOPES), **{name: ADDRESS, "AGENTIHOOKS_SWARM": "live"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout, run.stdout


@pytest.mark.feature("tests-never-reach-the-shared-database")
def test_a_test_that_reaches_for_a_database_elsewhere_fails(tmp_path: Path) -> None:
    run = pytest_run(tmp_path, "-n", "0", *planted(tmp_path, PLANTED))
    assert run.returncode == 1, run.stdout + run.stderr
    assert f"RemoteDatabase: {REFUSAL}" in run.stdout, run.stdout
    assert f"AssertionError: {REFUSAL}" in run.stdout, run.stdout


@pytest.mark.feature("tests-never-reach-the-shared-database")
def test_the_feature_suite_refuses_a_database_elsewhere(tmp_path: Path) -> None:
    run = pytest_run(
        tmp_path,
        "-n",
        "0",
        "--confcutdir=tests/features",
        "tests/features/test_tick_cached_ledger.py",
        **{"AGENTIHOOKS_FEATURE_SUITE": "1", DATABASE: ADDRESS},
    )
    assert run.returncode == 1, run.stdout + run.stderr
    assert f"RemoteDatabase: {REFUSAL}" in run.stdout, run.stdout


@pytest.mark.feature("tests-never-reach-the-shared-database")
def test_the_guard_forgets_every_ledger_server(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import ledger_link
    from tests.features import database_guard

    for name in ("AGENTIHOOKS_HOSTED_LEDGER_URL", "LEDGER_URL", "SWARM_URL"):
        monkeypatch.setenv(name, "https://ledger.invalid")
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_AGENT_TOKEN", "fixture")
    database_guard.install()
    assert ledger_link.remote() is False
    assert ledger_link.base().startswith("http://127.0.0.1:")


@pytest.mark.feature("tests-never-reach-the-shared-database")
def test_a_nested_run_still_takes_only_its_share_of_a_file(tmp_path: Path) -> None:
    source = "import pytest\n\n\n@pytest.mark.parametrize('number', range(5))\ndef test_case(number):\n    pass\n"
    run = pytest_run(
        tmp_path,
        "-rp",
        "-p",
        "no:xdist",
        "-p",
        "tests.inbox.records_backend",
        *planted(tmp_path, source),
        AGENTIHOOKS_TEST_RECORDS_SHARE="2/3",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.findall(r"^PASSED \S+::test_case\[(\d)\]$", run.stdout, re.M) == ["1", "4"], run.stdout


@pytest.mark.feature("tests-never-reach-the-shared-database")
@pytest.mark.parametrize(
    ("address", "service", "remote"),
    [
        ("postgresql://postgres@127.0.0.1:5434/ledger", "", False),
        ("postgresql://postgres@localhost/ledger", "", False),
        ("postgresql://postgres@[::1]/ledger", "", False),
        ("host=/var/run/postgresql dbname=ledger", "", False),
        ("dbname=ledger", "", False),
        ("dbname=ledger", "database.invalid", True),
        (ADDRESS, "", True),
        ("postgresql://ledger@127.0.0.1,database.invalid/ledger", "", True),
        ("host=localhost hostaddr=192.0.2.1 dbname=ledger", "", True),
        ("host=192.0.2.1 dbname=ledger", "", True),
    ],
)
def test_only_a_database_on_this_machine_is_a_test_database(
    monkeypatch: pytest.MonkeyPatch, address: str, service: str, remote: bool
) -> None:
    from tests.features import database_guard

    monkeypatch.setenv("PGHOST", service)
    assert database_guard.remote(address) is remote
