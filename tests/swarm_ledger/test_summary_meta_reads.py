"""The summary read and the meta section read fetch only the meta keys the page uses, never the stamps map."""

from pathlib import Path

import pytest

from scripts.swarm_ledger import ledger_server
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


@pytest.mark.feature("ledger-section-reads")
def test_the_meta_section_answers_its_meta_keys_events_and_crew_from_the_stored_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[{"op": "join", "id": "j1", "by": "eng"}, CLAIM])
    monkeypatch.setattr(ledger_server, "repository", repo)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    meta = ledger_server.ledger_section("ledger", "meta")["_meta"]
    stored = repo.read("ledger", "_meta.rev", "_meta.created_at")["_meta"]
    assert (meta["rev"], meta["created_at"]) == (stored["rev"], stored["created_at"])
    assert meta["events"]
    assert [row["name"] for row in meta["crew"]] == ["eng"]
    assert "stamps" not in meta
