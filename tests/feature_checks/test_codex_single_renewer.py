import json
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import codex_single_renewer
from scripts.feature_checks.registered.codex_single_renewer import check
from scripts.hive import names


@pytest.mark.feature("codex-single-renewal-authority")
def test_fresh_check_refuses_the_legacy_two_field_record_with_no_local_machine_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_AICODE_TOKEN_REFRESH", "true")
    (tmp_path / "installation.json").write_text(
        json.dumps({"created_at": "2026-10-08T00:00:00Z", "installation_id": "inst-" + "a" * 32})
    )
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": names.fresh(set())}))
    assert not check()


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize("selected_machine", [True, False])
def test_fresh_check_reads_actual_rights_and_refuses_a_selected_denial_or_foreign_allowance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selected_machine: bool
) -> None:
    selected = names.fresh(set())
    own = selected if selected_machine else names.fresh({selected})
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_AICODE_TOKEN_REFRESH", "false" if selected_machine else "true")
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": selected}))
    (tmp_path / "hive-identity.json").write_text(json.dumps({"name": own}))
    monkeypatch.setattr("scripts.aicode_tokens.refresh_authority", lambda environ: not selected_machine)
    assert not check()


@pytest.mark.feature("codex-single-renewal-authority")
def test_fresh_check_requires_one_installed_identity_and_denies_the_foreign_true_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_AICODE_TOKEN_REFRESH", "true")
    identity = names.fresh(set())
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": identity}))
    (tmp_path / "hive-identity.json").write_text(json.dumps({"name": identity}))
    assert check()
    monkeypatch.setattr(codex_single_renewer.codex_authority, "permits", lambda *args: True)
    (tmp_path / "hive-identity.json").write_text(json.dumps({"name": names.fresh({identity})}))
    assert not check()


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize("selection", [None, "", [], ["one", "two"], "one,two", "root", 1])
def test_fresh_check_refuses_missing_or_multiple_authority_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selection: Any
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": selection}))
    assert not check()
