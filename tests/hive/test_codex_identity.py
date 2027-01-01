import json
from pathlib import Path
from typing import Any

import pytest

from scripts import aicode_tokens
from scripts.feature_checks.registered.codex_single_renewer import check
from scripts.hive import daemon, registry
from tests.store_double import StoreDouble

OWN = "hive-gq8n"


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize(
    "logical, canonical",
    [
        ("root", OWN),
        ("fb920bfa845151ab", "hive-j5ba"),
        ("0e6c139894bc3d24", "hive-8k2g"),
        ("06db8fa06259f56a", "hive-z54s"),
    ],
)
def test_a_legacy_machine_uses_the_canonical_record_name_from_its_beat_without_a_store_read_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logical: str, canonical: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv(aicode_tokens.REFRESH_FLAG, "true")
    monkeypatch.setenv("SWARM_HIVE_ID", "untrusted-member-name")
    (tmp_path / "installation.json").write_text(
        json.dumps({"created_at": "2026-10-08T00:00:00Z", "installation_id": "inst-" + "a" * 32})
    )
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": OWN}))
    assert registry.seeded_id() == ""
    redis = StoreDouble()
    registry.update(redis, logical, [f"name={canonical}"])
    monkeypatch.setattr(daemon, "RESTORE", {})
    monkeypatch.setattr(daemon, "JOINED", set())
    monkeypatch.setattr(daemon, "emit_presence", lambda *args: None)
    report: dict[str, Any] = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report)
    daemon.beat(redis, logical)
    assert json.loads((tmp_path / "hive-identity.json").read_text()) == {"name": canonical}
    monkeypatch.setattr(registry, "show", lambda *args: pytest.fail("store read at session start"))
    assert aicode_tokens.refresh_authority({aicode_tokens.REFRESH_FLAG: "true"}) is (canonical == OWN)
    assert check()
