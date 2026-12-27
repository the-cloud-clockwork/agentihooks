import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.hive import nats_grant
from tests.events import nats_server
from tests.events.test_member_account_nats import Accounts
from tests.events.test_member_account_nats import accounts as accounts
from tests.hive.test_nats_grant import signer as signer


@pytest.mark.feature("ci-nats-test-stores")
def test_ci_server_storage_keeps_data_after_shutdown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CI", "true")
    memory = tmp_path / "memory"
    memory.mkdir()
    monkeypatch.setattr(nats_server, "MEMORY", memory)
    monkeypatch.setattr(nats_server.shutil, "disk_usage", lambda _: SimpleNamespace(total=2 << 30, free=1 << 30))
    store = tmp_path / "kept"
    with nats_server.storage(store) as held:
        assert held.is_relative_to(memory)
        held.mkdir()
        (held / "message").write_bytes(b"kept after shutdown")
    assert (store / "message").read_bytes() == b"kept after shutdown"


@pytest.mark.feature("ci-nats-test-stores")
@pytest.mark.parametrize("room", [None, (257 << 20, 64 << 20), (2 << 30, 64 << 20), (64 << 20, (32 << 20) - 1)])
def test_ci_uses_available_memory_and_falls_back_to_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, room: tuple[int, int] | None
) -> None:
    monkeypatch.setenv("CI", "true")
    memory = tmp_path / "memory"
    if room is not None:
        memory.mkdir()
        total, free = room
        monkeypatch.setattr(nats_server.shutil, "disk_usage", lambda _: SimpleNamespace(total=total, free=free))
    monkeypatch.setattr(nats_server, "MEMORY", memory)
    store = tmp_path / "store"
    with nats_server.storage(store) as held:
        if room is None or room[1] < nats_server.MEMORY_ROOM:
            assert held == store
        else:
            assert held.is_relative_to(memory)


@pytest.mark.feature("ci-nats-test-stores")
def test_signed_grants_server_keeps_both_stores_in_memory(signer: nats_grant.Signer, tmp_path: Path) -> None:
    assert signer.url.startswith("nats://127.0.0.1:")
    config = (tmp_path / "nats.conf").read_text()
    folders = re.findall(r'(?:store_dir|dir): "([^"]+)"', config)
    assert len(folders) == 2
    assert all(Path(folder).is_relative_to(nats_server.MEMORY) for folder in folders)


@pytest.mark.feature("ci-nats-test-stores")
def test_member_account_server_keeps_both_stores_in_memory(accounts: Accounts) -> None:
    config = json.loads(accounts.config.read_text())
    assert Path(config["jetstream"]["store_dir"]).is_relative_to(nats_server.MEMORY)
    assert Path(config["resolver"]["dir"]).is_relative_to(nats_server.MEMORY)
