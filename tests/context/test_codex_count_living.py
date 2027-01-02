"""The Codex count takes a saved connection record only on its own machine and only while something runs behind it."""

import json
import socket
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from hooks.context import account_sessions
from scripts.codex_session import binding, supervisor

pytestmark = pytest.mark.unit
HERE = socket.gethostname()


def record(name: str, **changes: Any) -> str:
    fields: dict[str, Any] = {"account": name, "state": binding.CONNECTED, "host_id": HERE, **changes}
    return json.dumps(
        asdict(binding.TransportRecord(f"exe-{name}", 1, "eng-1@sw", "engineer@1", "t1", f"unix:///{name}", **fields))
    )


@pytest.fixture(autouse=True)
def started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supervisor, "start_time", lambda pid: 7 if pid == 70 else None)
    monkeypatch.setattr(account_sessions, "_LAST_HELD", set[tuple[str, str]]())


def held(monkeypatch: pytest.MonkeyPatch, *raws: str) -> set[str]:
    monkeypatch.setattr(binding, "transport_records", lambda: list(raws))
    return {account for _, account in account_sessions.managed_held()}


@pytest.mark.feature("codex-count-living-servers")
def test_a_record_counts_only_while_its_own_server_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    assert held(
        monkeypatch,
        record("alive", server_pid=70, server_start_identity=7),
        record("dead", server_pid=71, server_start_identity=7),
        record("reused", server_pid=70, server_start_identity=6),
    ) == {"alive"}


@pytest.mark.feature("codex-count-living-servers")
def test_a_record_of_another_machine_is_left_to_the_report_of_its_hive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    raw = record("alpha", host_id="another-machine", server_pid=70, server_start_identity=7)
    monkeypatch.setattr(binding, "transport_records", lambda: [raw])
    monkeypatch.setattr(account_sessions, "hive_held", lambda harness: {"alpha": 1})
    assert account_sessions.codex_sessions_by_account(tmp_path) == {"alpha": 1}


@pytest.mark.feature("codex-count-living-servers")
def test_a_launch_counts_before_its_server_starts_while_its_launcher_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    assert held(
        monkeypatch,
        record("launching", state=binding.STARTING, bridge_owner=f"{HERE}:70"),
        record("abandoned", state=binding.STARTING, bridge_owner=f"{HERE}:71"),
    ) == {"launching"}


@pytest.mark.feature("codex-count-living-servers")
def test_a_record_of_unknown_machine_or_server_identity_keeps_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    assert held(
        monkeypatch,
        record("nowhere", host_id="", server_pid=71, server_start_identity=7),
        record("unproven", server_pid=71),
    ) == {"nowhere", "unproven"}
