import argparse
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import install


@pytest.fixture
def profile_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Mock]:
    profiles = tmp_path / "profiles"
    for name in ("coding", "memory"):
        (profiles / name).mkdir(parents=True)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"targets": {"global": {"claude": {"profile": "coding"}}}}))
    monkeypatch.setattr(install, "PROFILES_DIR", profiles)
    monkeypatch.setattr(install, "STATE_JSON", state)
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_get_user_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_get_shared_bundle_path", lambda: None)
    adapter = Mock()
    adapter.home.return_value = tmp_path / "target"
    monkeypatch.setattr(install, "get_adapter", lambda target: adapter)
    consumer = Mock(side_effect=RuntimeError("reached the install consumer"))
    monkeypatch.setattr(install, "_validate_mcp_transport_or_exit", consumer)
    return state, consumer


@pytest.mark.feature("hive-global-profile-chain-complete")
@pytest.mark.parametrize("linked", [False, True])
def test_global_install_refuses_a_partly_resolved_requested_chain(
    tmp_path: Path, profile_install: tuple[Path, Mock], capsys: pytest.CaptureFixture[str], linked: bool
) -> None:
    state, consumer = profile_install
    if linked:
        saved = json.loads(state.read_text())
        saved["linked_profiles"] = [{"name": "unavailable", "path": str(tmp_path / "absent")}]
        state.write_text(json.dumps(saved))
    before = state.read_text()
    args = argparse.Namespace(profile="coding,unavailable", install_target="claude")
    with pytest.raises(SystemExit) as stopped:
        install._install_global_inner(args)
    assert stopped.value.code == 1
    assert "unavailable" in capsys.readouterr().err
    consumer.assert_not_called()
    assert state.read_text() == before


@pytest.mark.feature("hive-global-profile-chain-complete")
@pytest.mark.parametrize("profile", ["coding", "coding,memory", " coding , memory "])
def test_global_install_admits_a_complete_requested_chain(profile_install: tuple[Path, Mock], profile: str) -> None:
    state, consumer = profile_install
    before = state.read_text()
    with pytest.raises(RuntimeError, match="reached the install consumer"):
        install._install_global_inner(argparse.Namespace(profile=profile, install_target="claude"))
    consumer.assert_called_once_with()
    assert state.read_text() == before


@pytest.mark.feature("hive-global-profile-chain-complete")
def test_profile_resolution_remains_tolerant_for_other_callers(profile_install: tuple[Path, Mock]) -> None:
    resolved = install._resolve_profile_chain("coding,unavailable")
    assert [name for name, _ in resolved] == ["coding"]


@pytest.mark.feature("hive-global-profile-chain-complete")
def test_global_install_reports_every_missing_requested_profile(
    profile_install: tuple[Path, Mock], capsys: pytest.CaptureFixture[str]
) -> None:
    state, consumer = profile_install
    before = state.read_text()
    with pytest.raises(SystemExit) as stopped:
        install._install_global_inner(argparse.Namespace(profile="coding,missing-z,missing-a", install_target="claude"))
    assert stopped.value.code == 1
    assert capsys.readouterr().err == "ERROR: Unresolved profiles in requested chain: missing-a, missing-z\n"
    consumer.assert_not_called()
    assert state.read_text() == before
