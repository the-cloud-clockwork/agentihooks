from pathlib import Path

import pytest

from scripts.swarm_ledger import storage
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger import conftest


@pytest.fixture(
    scope="module", params=[conftest.MEMORY_ROOM, conftest.MEMORY_ROOM - 1], ids=["with-room", "without-room"]
)
def memory_free(request: pytest.FixtureRequest) -> int:
    return request.param


@pytest.mark.feature("shared-ledger-folder-off-the-runner-disk")
def test_the_shared_ledger_folder_is_in_memory_only_with_room(memory_free: int, ledger_dir: Path) -> None:
    in_memory = ledger_dir.stat().st_dev == conftest.MEMORY.stat().st_dev
    assert in_memory == (memory_free >= conftest.MEMORY_ROOM)
    repository = storage.default()
    assert isinstance(repository, SQLiteLedgerRepository)
    assert repository.path.parent == ledger_dir
