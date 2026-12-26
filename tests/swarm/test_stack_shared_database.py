from pathlib import Path

import pytest
import yaml

from scripts.swarm import stack_env, stack_init


def test_adoption_keeps_shared_connections_in_stack_and_client(tmp_path):
    database = "postgresql://ledger@database.internal/ledger"
    chosen = {"AGENTIHOOKS_SWARM_DATABASE_URL": database}
    (tmp_path / "stack").mkdir()
    env_file = tmp_path / "stack" / ".env"
    stack_init.adopt(env_file, chosen)
    values = stack_env.settings(env_file)
    assert {key: values[key] for key in chosen} == chosen
    client = dict(line.split("=", 1) for line in stack_env.client_env(values).splitlines())
    assert {key: client[key] for key in chosen} == chosen
    assert client["LEDGER_URL"] == "http://127.0.0.1:8765"


def test_a_client_gets_the_database_and_the_nats_of_the_settings():
    values = {
        "SWARM_PORT": "8767",
        "SWARM_NATS_PASSWORD": "pw",
        "SWARM_NATS_PORT": "4223",
        "SWARM_BUS_URL": "nats://swarm:pw@nats:4222",
        "AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@shared/ledger",
    }
    assert stack_env.client_env(values) == (
        "AGENTIHOOKS_DEPLOYMENT=compose\n"
        "LEDGER_URL=http://127.0.0.1:8767\n"
        "AGENTIHOOKS_SWARM_STORE=records\n"
        "AGENTIHOOKS_BUS=nats\n"
        "AGENTIHOOKS_BUS_URL=nats://swarm:pw@127.0.0.1:4223\n"
        "AGENTIHOOKS_SWARM_DATABASE_URL=postgresql://ledger@shared/ledger\n"
    )


def test_initialization_retains_selected_urls_and_shell_quotes_database_options(tmp_path):
    import shlex
    from unittest.mock import patch

    chosen = {
        "AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@shared/ledger?sslmode=verify-full&sslrootcert=/certs/ca.crt",
    }
    env_file = tmp_path / "settings"
    values = stack_env.settings(env_file, chosen)
    assert {key: values[key] for key in chosen} == chosen
    assert {key: stack_env.read_env(env_file)[key] for key in chosen} == chosen
    args = shlex.split(stack_env.client_env(values))
    assert f"AGENTIHOOKS_SWARM_DATABASE_URL={chosen['AGENTIHOOKS_SWARM_DATABASE_URL']}" in args
    before = env_file.read_bytes()
    with patch.object(stack_env, "write_private") as writer:
        assert stack_env.settings(env_file, chosen) == values
        writer.assert_not_called()
    assert env_file.read_bytes() == before


def test_native_initialization_propagates_shared_settings_without_adoption(tmp_path, monkeypatch):
    import io

    from tests.swarm.test_stack_init import Docker

    monkeypatch.setattr(stack_init.shutil, "which", lambda name: f"/usr/bin/{name}")
    chosen = {
        "AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@shared/ledger",
    }
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), **chosen}
    out = io.StringIO()
    assert stack_init.init(["--no-start"], environ, Docker(), None, out, "demo-swarm") == 0
    folder = tmp_path / "swarm-stack"
    assert {key: stack_env.read_env(folder / ".env")[key] for key in chosen} == chosen
    assert {key: stack_env.read_env(folder / "client.env")[key] for key in chosen} == chosen
    assert all(value not in out.getvalue() for value in chosen.values())


@pytest.mark.feature("stack-starts-on-records")
def test_every_compose_process_follows_the_one_redis_the_settings_name() -> None:
    root = Path(__file__).parents[2]
    for compose in (root / "compose.yaml", root / "scripts/swarm/stack/compose.yaml"):
        services = yaml.safe_load(compose.read_text())["services"]
        for service in ("swarm", "api", "controller", "hive"):
            named = services[service]["environment"]["AGENTIHOOKS_SWARM_REDIS_URL"]
            assert named == "${AGENTIHOOKS_SWARM_REDIS_URL:-}", service
