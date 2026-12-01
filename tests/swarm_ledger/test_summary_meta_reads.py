"""The summary read and the meta section read fetch only the meta keys the page uses, never the stamps map."""

from pathlib import Path

import pytest

from scripts.swarm_ledger.api import summary
from tests.swarm_ledger.test_repository_outbox import CLAIM, store

USED = {*summary.META_KEPT, "events", "members"}


@pytest.mark.feature("ledger-summary-read")
@pytest.mark.parametrize("keys", [summary.READS, summary.PART_READS["meta"]], ids=["summary", "meta-section"])
def test_the_summary_reads_fetch_only_the_meta_keys_they_use(tmp_path: Path, keys: tuple[str, ...]) -> None:
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    assert repo.read("ledger", "_meta.stamps")["_meta"]["stamps"]
    meta = repo.read("ledger", *(key for key in keys if key != "tasks"))["_meta"]
    assert "stamps" not in meta
    assert set(meta) <= USED
    assert {"rev", "created_at", "events", "members"} <= set(meta)
