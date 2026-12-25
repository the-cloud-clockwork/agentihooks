"""Hive members live in the swarm's records alone: no Redis client is named here and no member gets a Redis login."""

import ast
import json
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import openbao_kv
from scripts.hive import auth, cli, daemon, invite, machine, registry, server
from tests.hive.test_invite import BAO_TOKEN, BAO_URL, LIKE, RECORD, URL, Bao

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MODULES = sorted(path for part in ("hive", "hub") for path in (ROOT / "scripts" / part).rglob("*.py"))
CLIENT = ("redis", "scripts.storage.redis_backend")
RELEASE = "2.17.1581"
OLD = "AGENTIHOOKS_HIVE_REDIS_URL=redis://older.example:6379/0\n"


def _named(path: Path) -> set[str]:
    """Every module the file names in an import, type checking blocks and import_module calls included."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.update((node.module, *(f"{node.module}.{alias.name}" for alias in node.names)))
        elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("import_module") and node.args:
            named = node.args[0]
            if isinstance(named, ast.Constant):
                found.add(str(named.value))
    return found


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The swarm's records, refusing every command only a Redis server answers."""
    from tests.store_double import StoreDouble

    held: Any = StoreDouble()

    def refuse(name: str) -> Any:
        raise AssertionError(f"{name} asks a Redis server")

    monkeypatch.setattr(held, "_on_the_server", refuse)
    return held


@pytest.fixture
def endpoint(store: Any) -> Iterator[str]:
    httpd = server.make_server(store, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("path", MODULES, ids=lambda path: str(path.relative_to(ROOT)))
@pytest.mark.feature("hive-members-without-redis")
def test_no_hive_or_hub_module_names_the_redis_client(path: Path) -> None:
    named = {name for name in _named(path) if any(name == one or name.startswith(f"{one}.") for one in CLIENT)}
    assert named == set()


@pytest.mark.feature("hive-members-without-redis")
def test_a_member_is_minted_refreshed_and_revoked_on_records_alone(store: Any) -> None:
    grant = auth.mint(store, "laptop")
    assert sorted(grant) == ["id", "ledger_credential", "name"]
    assert auth.refresh(store, grant["ledger_credential"]) == {"id": grant["id"], "name": "laptop"}

    auth.settle_masters(store, {auth.MASTERS_ENV: grant["id"]})
    assert auth.masters(store) == {grant["id"]}

    auth.revoke(store, grant["id"])
    assert auth.members(store) == {} and auth.ledger_member(store, grant["ledger_credential"]) is None
    with pytest.raises(auth.HiveError, match="belongs to no hive member"):
        auth.refresh(store, grant["ledger_credential"])
    with pytest.raises(auth.NoMember):
        auth.revoke(store, grant["id"])


@pytest.mark.feature("hive-members-without-redis")
def test_an_invite_writes_no_redis_address(store: Any) -> None:
    fake = Bao({LIKE: {"credential": f"AGENTIHOOKS_HIVE_URL={URL}\n{OLD}"}})
    invite.invite(store, openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, fake), invite.Request("hive-ab23", RECORD, like=LIKE))

    [member] = auth.members(store)
    written = fake.records[RECORD]["credential"]
    assert f"AGENTIHOOKS_HIVE_ID={member}\n" in written
    assert "REDIS" not in written


@pytest.mark.feature("hive-members-without-redis")
def test_a_delivery_to_a_machine_names_no_redis() -> None:
    assert [*machine.Delivery.__dataclass_fields__] == ["url", "ledger_ca"]


@pytest.mark.feature("hive-members-without-redis")
def test_a_host_on_an_older_release_still_finds_the_field_it_reads(store: Any, endpoint: str) -> None:
    grant = auth.mint(store, "laptop")
    body = json.dumps({"ledger_credential": grant["ledger_credential"], "member": "pod-0"}).encode()
    with urllib.request.urlopen(urllib.request.Request(endpoint + "/hive/refresh", data=body), timeout=5) as response:
        assert json.load(response) == {"id": grant["id"], "name": "laptop", "redis_url": ""}


@pytest.mark.feature("hive-members-without-redis")
def test_a_refresh_saves_no_redis_address_and_drops_the_one_it_held(store: Any, endpoint: str, tmp_path: Path) -> None:
    grant = auth.mint(store, "laptop")
    environ = {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AGENTIHOOKS_HIVE_URL": endpoint,
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": grant["ledger_credential"],
    }
    saved = registry.home(environ) / auth.ENV_FILE
    saved.write_text(f"{OLD}AGENTIHOOKS_BUS=nats\n")

    assert cli.refresh_env(environ) == grant["id"]

    assert "REDIS" not in saved.read_text() and "AGENTIHOOKS_BUS=nats\n" in saved.read_text()
    assert environ["AGENTIHOOKS_HIVE_ID"] == grant["id"] and "AGENTIHOOKS_HIVE_REDIS_URL" not in environ


@pytest.mark.feature("hive-members-without-redis")
def test_the_hive_service_opens_the_records_anew_and_no_redis_pool(store: Any) -> None:
    beating, waiting = daemon.clients(store)
    assert beating is not waiting and store not in (beating, waiting)
    assert {type(beating).__name__, type(waiting).__name__} == {"StoreClient"}


@pytest.mark.feature("hive-members-without-redis")
def test_a_swarm_still_on_redis_is_refused_with_the_release_that_moves_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "redis")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://127.0.0.1:1/0")

    assert cli.main(["list"]) == 1
    assert RELEASE in capsys.readouterr().err
