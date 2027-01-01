import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import codex_refresh_kick
from scripts import aicode_tokens, codex_refresh, install
from scripts.hive import registry
from scripts.swarm_v2.keyspace import INSTALLATION_FILE

FLAG = aicode_tokens.REFRESH_FLAG
OWN = "hive-gq8n"
OTHER = "hive-j5ba"
FIELD = "codex_renewal_authority"


def _installed(home: Path, authority: Any, identity: str = OWN) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / INSTALLATION_FILE).write_text(json.dumps({"hive_id": identity}))
    (home / "hive-identity.json").write_text(json.dumps({"name": identity}))
    (home / "state.json").write_text(json.dumps({FIELD: authority}))


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize("authority", [OTHER, "", None, [OWN, OTHER], f"{OWN},{OTHER}", "root", 1])
def test_a_true_flag_on_a_foreign_or_unconfigured_machine_grants_no_right(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, authority: Any
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    _installed(tmp_path, authority)
    assert not aicode_tokens.refresh_authority({FLAG: "true", "SWARM_HIVE_ID": OTHER})


@pytest.mark.feature("codex-single-renewal-authority")
def test_only_the_installed_machine_and_true_flag_together_allow_renewal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    _installed(tmp_path, OWN)
    assert registry.seeded_id() == OWN
    assert aicode_tokens.refresh_authority({FLAG: " True "})
    assert not aicode_tokens.refresh_authority({FLAG: "false"})
    assert not aicode_tokens.refresh_authority({})
    _installed(tmp_path, OWN, OTHER)
    assert not aicode_tokens.refresh_authority({FLAG: "true", "AGENTIHOOKS_HIVE_ID": OWN})


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize("record", [None, "{", "[]", '{"codex_renewal_authority": "hive-gq8n"}'])
def test_missing_or_unreadable_identity_and_state_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str | None
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    if record is not None:
        (tmp_path / "state.json").write_text(record)
    assert not aicode_tokens.refresh_authority({FLAG: "true"})


@pytest.mark.feature("codex-single-renewal-authority")
def test_the_foreign_machine_command_and_kick_stop_before_store_or_process_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    _installed(tmp_path, OTHER)
    monkeypatch.setattr(codex_refresh, "_settings", lambda *args: pytest.fail("foreign store access"))
    monkeypatch.setattr(codex_refresh_kick.shutil, "which", lambda *args: pytest.fail("foreign process"))
    assert codex_refresh.main([], {FLAG: "true"}) == 0
    assert codex_refresh.NOT_AUTHORITY in capsys.readouterr().out
    assert not codex_refresh_kick.kick(tmp_path, {FLAG: "true"})
    assert not (tmp_path / codex_refresh_kick.STAMP).exists()


@pytest.mark.feature("codex-single-renewal-authority")
def test_the_local_machine_snapshot_rejects_an_unnamed_record_and_never_uses_a_seeded_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    authority = importlib.import_module("scripts.codex_authority")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    _installed(tmp_path, OWN)
    authority.remember_machine({"name": "root"})
    assert authority.machine() == ""
    assert not aicode_tokens.refresh_authority({FLAG: "true"})
    authority.remember_machine({"name": OWN})
    assert authority.machine() == OWN
    assert aicode_tokens.refresh_authority({FLAG: "true"})


@pytest.mark.feature("codex-single-renewal-authority")
def test_install_snapshots_one_bundle_identity_and_replaces_the_old_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    authority = importlib.import_module("scripts.codex_authority")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    selection = bundle / "codex-renewal.json"
    selection.write_text(json.dumps({"authority": OWN}))
    state = {"unrelated": True, FIELD: OTHER}
    monkeypatch.setattr(install, "STATE_JSON", tmp_path / "installed.json")
    monkeypatch.setattr(install, "_get_bundle_path", lambda: bundle)
    install._snapshot_codex_authority(state, bundle)
    assert state == {"unrelated": True, FIELD: OWN}
    selection.write_text(json.dumps({"authority": OTHER}))
    assert state[FIELD] == OWN
    install._snapshot_codex_authority(state, bundle)
    assert state[FIELD] == OTHER
    selection.write_text(json.dumps({"authority": [OWN, OTHER]}))
    install._snapshot_codex_authority(state, bundle)
    assert state[FIELD] == ""
    assert authority.snapshot(None) == ""
