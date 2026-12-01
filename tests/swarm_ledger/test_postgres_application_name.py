import signal
import socket
import sys
from typing import Any

import psycopg2
import pytest

from scripts.swarm_ledger import api_service, composition, ledger_server, warm_writer
from scripts.swarm_ledger.repository import postgres

ADDRESS = "postgresql://ledger@db.test/ledger"


class Raw:
    closed = False

    def cursor(self) -> "Raw":
        return self

    def __enter__(self) -> "Raw":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, parameters: object) -> None:
        return None

    def fetchone(self) -> tuple[int, int]:
        return (100, 3)

    def rollback(self) -> None:
        return None


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    settings: list[dict[str, Any]] = []

    def connect(address: str, **kwargs: Any) -> Raw:
        settings.append(kwargs)
        return Raw()

    monkeypatch.setattr(postgres, "POOLS", {})
    monkeypatch.setattr(postgres, "ROLE", None, raising=False)
    monkeypatch.setattr(psycopg2, "connect", connect)
    monkeypatch.setattr(socket, "gethostname", lambda: "hive-3")
    monkeypatch.setattr(signal, "signal", lambda signum, handler: None)
    return settings


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_a_new_connection_sends_the_shared_session_settings_unchanged(sent: list[dict[str, Any]]) -> None:
    postgres.Pool(ADDRESS).take()
    settings = dict(sent[0])
    settings.pop("fallback_application_name", None)
    assert settings == postgres.SESSION


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_a_connection_opened_after_a_role_is_registered_names_that_role_and_the_host(
    sent: list[dict[str, Any]],
) -> None:
    postgres.serve_as("warm-writer")
    postgres.Pool(ADDRESS).take()
    assert sent[0]["fallback_application_name"] == "warm-writer@hive-3"


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_a_connection_with_no_registered_role_names_the_program_and_the_host(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks ledger watch", "--slug", "demo"])
    postgres.Pool(ADDRESS).take()
    monkeypatch.setattr(sys, "argv", ["/opt/venv/bin/agentihooks", "swarm", "tick"])
    postgres.Pool(f"{ADDRESS}-other").take()
    assert [settings["fallback_application_name"] for settings in sent] == [
        "agentihooks ledger watch@hive-3",
        "agentihooks@hive-3",
    ]


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_the_name_is_only_a_fallback_so_an_application_name_in_the_address_or_environment_wins(
    sent: list[dict[str, Any]],
) -> None:
    postgres.serve_as("ledger-api")
    postgres.Pool(ADDRESS).take()
    assert "application_name" not in sent[0]
    assert sent[0]["fallback_application_name"] == "ledger-api@hive-3"


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_the_ledger_server_registers_its_role_before_it_serves(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str] = []
    monkeypatch.setattr(sys, "argv", ["agentihooks ledger serve", "--serve"])
    monkeypatch.setattr(composition, "wire", lambda: None)
    monkeypatch.setattr(ledger_server, "serve", lambda: names.append(postgres.application_name()))
    ledger_server.main()
    assert names == ["ledger-server@hive-3"]


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_the_ledger_api_service_registers_its_role_before_it_serves(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str] = []
    monkeypatch.setattr(composition, "wire", lambda: None)
    monkeypatch.setattr(api_service, "serve", lambda: names.append(postgres.application_name()))
    api_service.main(["--serve"])
    assert names == ["ledger-api@hive-3"]


@pytest.mark.feature("ledger-connection-names-role-and-host")
def test_the_warm_writer_registers_its_role_before_it_serves(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str] = []

    def serve(path: object, stopped: object) -> int:
        names.append(postgres.application_name())
        return 0

    monkeypatch.setattr(sys, "argv", ["agentihooks ledger writer", "serve"])
    monkeypatch.setattr(warm_writer, "serve", serve)
    assert warm_writer.main() == 0
    assert names == ["warm-writer@hive-3"]
