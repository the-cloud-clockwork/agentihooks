from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall
from tests.lifecycle.test_reinstall import ROOT, _commit, _origin_and_clone
from tests.lifecycle.test_reinstall import home as home

pytestmark = pytest.mark.feature("install-profiles-once")


@pytest.mark.parametrize(
    "name", ["tests/test_new.py", "docs/new.md", "feature-map.d/new.json", ".github/workflows/new.yml"]
)
@pytest.mark.feature("install-profiles-once")
def test_non_runtime_pull_moves_checkout_without_install(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    origin, clone = _origin_and_clone(tmp_path)
    (origin / name).parent.mkdir(parents=True, exist_ok=True)
    _commit(origin, name, "new\n")
    init, refresh = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)

    [outcome] = reinstall.run_sweep("python", ROOT, [clone], "")

    assert outcome.forwarded
    assert (clone / name).read_text() == "new\n"
    init.assert_not_called()
    refresh.assert_not_called()


@pytest.mark.feature("install-profiles-once")
def test_mixed_runtime_pull_still_installs(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin, clone = _origin_and_clone(tmp_path)
    (origin / "docs").mkdir()
    _commit(origin, "docs/new.md", "new\n")
    _commit(origin, "a.txt", "runtime\n")
    init = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    monkeypatch.setattr(reinstall, "refresh_rules", Mock(return_value=True))

    reinstall.run_sweep("python", ROOT, [clone], "")

    init.assert_called_once()


@pytest.mark.feature("install-profiles-once")
def test_non_runtime_pull_retries_a_pending_failed_install(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "runtime\n")
    init = Mock(side_effect=[False, True])
    monkeypatch.setattr(reinstall, "run_init", init)
    monkeypatch.setattr(reinstall, "refresh_rules", Mock(return_value=True))
    reinstall.run_sweep("python", ROOT, [clone], "")
    (origin / "docs").mkdir()
    _commit(origin, "docs/new.md", "new\n")

    reinstall.run_sweep("python", ROOT, [clone], "")

    assert init.call_count == 2
    assert not reinstall._pending_path().exists()


@pytest.mark.feature("install-profiles-once")
def test_checkout_moving_during_install_is_installed_next_sweep(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "two\n")
    calls: list[str] = []

    def install(python: str, root: Path) -> bool:
        calls.append((clone / "a.txt").read_text())
        if len(calls) == 1:
            _commit(origin, "a.txt", "three\n")
            reinstall._git(clone, "fetch", "origin")
            assert reinstall.fast_forward(clone)
        return True

    monkeypatch.setattr(reinstall, "run_init", install)
    monkeypatch.setattr(reinstall, "refresh_rules", Mock(return_value=True))

    reinstall.run_sweep("python", ROOT, [clone], "")
    reinstall.run_sweep("python", ROOT, [clone], "")

    assert calls == ["two\n", "three\n"]


@pytest.mark.feature("install-profiles-once")
def test_failed_refresh_remains_pending(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reinstall, "run_init", Mock(return_value=True))
    refresh = Mock(side_effect=[False, True])
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)

    assert reinstall.reinstall_once("python", ROOT, True) is False
    assert reinstall._pending_path().exists()
    assert reinstall.reinstall_once("python", ROOT, False) is True
    assert refresh.call_count == 2
