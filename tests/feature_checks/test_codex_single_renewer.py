import json
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import codex_single_renewer
from scripts.feature_checks.registered.codex_single_renewer import check
from scripts.hive import names


@pytest.mark.feature("codex-single-renewal-authority")
def test_fresh_check_requires_one_installed_identity_and_denies_the_foreign_true_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    identity = names.fresh(set())
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": identity}))
    assert check()
    monkeypatch.setattr(codex_single_renewer.codex_authority, "permits", lambda *args: True)
    assert not check()


@pytest.mark.feature("codex-single-renewal-authority")
@pytest.mark.parametrize("selection", [None, "", [], ["one", "two"], "one,two", "root", 1])
def test_fresh_check_refuses_missing_or_multiple_authority_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selection: Any
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    (tmp_path / "state.json").write_text(json.dumps({"codex_renewal_authority": selection}))
    assert not check()
