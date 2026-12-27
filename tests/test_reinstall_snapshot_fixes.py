import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_reinstall_snapshot import _cleaned, _forced_init, _old_install, _quiet_daemon


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_platform_without_fcntl_never_restores_under_a_running_reinstall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state = install.AGENTIHOOKS_STATE_DIR
    _cleaned(install)
    monkeypatch.setattr(reinstall_snapshot, "fcntl", None)
    assert reinstall_snapshot.recover(state) == 0
    assert not (install.CLAUDE_HOME / "settings.json").exists()
    assert (reinstall_snapshot.snapshot_dir(state) / "manifest.json").exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_stopped_daemon_is_not_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import mcp_daemon, reinstall_snapshot

    monkeypatch.setattr(mcp_daemon, "status", lambda: SimpleNamespace(running=False))
    assert reinstall_snapshot._running_daemon() is None


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_failure_after_the_cleaning_target_installed_keeps_the_new_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import herdr_setup, install, reinstall_snapshot
    from scripts.init_reporter import run_init

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)

    def installed(args: Namespace) -> None:
        install._clean_state_dir()
        install._save_state({"installed_at": "new"})

    args = _forced_init(monkeypatch, install, installed)

    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(herdr_setup, "init_step", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_init(args, install)
    assert install._load_state()["installed_at"] == "new"
    assert not (install.CLAUDE_HOME / "settings.json").exists()
    assert not reinstall_snapshot.snapshot_dir(install.AGENTIHOOKS_STATE_DIR).exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_file_that_vanishes_before_its_copy_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state = install.AGENTIHOOKS_STATE_DIR
    (state / "ctx_refresh_gone.json").write_text("{}")
    copy2 = reinstall_snapshot.shutil.copy2

    def vanishing(source: str, destination: str, **kwargs: bool) -> object:
        if Path(source).name in {"ctx_refresh_gone.json", "session.flag"}:
            Path(source).unlink()
        return copy2(source, destination, **kwargs)

    monkeypatch.setattr(reinstall_snapshot.shutil, "copy2", vanishing)
    taken: list[list[str]] = []

    def work() -> None:
        taken.extend(json.loads((reinstall_snapshot.snapshot_dir(state) / "manifest.json").read_text())["items"])

    reinstall_snapshot.run(state, work, install.CLAUDE_HOME)
    originals = [original for original, _ in taken]
    assert str(state / "ctx_refresh_gone.json") not in originals
    assert str(state / "prod_bypass") in originals
    assert not reinstall_snapshot.snapshot_dir(state).exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_reinstall_that_fails_after_its_snapshot_vanished_keeps_its_own_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state = install.AGENTIHOOKS_STATE_DIR
    settings = install.CLAUDE_HOME / "settings.json"

    def work() -> None:
        reinstall_snapshot.discard(state)
        settings.write_text("new")
        raise RuntimeError("the install stopped")

    with pytest.raises(RuntimeError, match="the install stopped"):
        reinstall_snapshot.run(state, work, install.CLAUDE_HOME)
    assert settings.read_text() == "new"
    assert not (state / "logs" / "reinstall-restore.log").exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_restore_that_fails_is_set_aside_and_not_retried(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state = install.AGENTIHOOKS_STATE_DIR
    _cleaned(install)
    calls: list[Path] = []

    def denied(target: Path, source: Path, displaced: Path) -> str | None:
        calls.append(target)
        raise PermissionError(f"denied {target}")

    monkeypatch.setattr(reinstall_snapshot, "_put_back", denied)
    with pytest.raises(PermissionError):
        reinstall_snapshot.recover(state)
    root = reinstall_snapshot.snapshot_dir(state)
    assert not (root / "manifest.json").exists()
    assert (root / "manifest.failed").exists()
    assert (root / "items" / "0").is_symlink() or (root / "items" / "0").exists()
    assert reinstall_snapshot.recover(state) == 0
    assert len(calls) == 1
    log = (state / "logs" / "reinstall-restore.log").read_text()
    assert log.count('"failed"') == 1
    assert "denied" in log


@pytest.mark.feature("forced-install-keeps-the-told-list")
def test_a_forced_install_clean_step_keeps_the_told_list(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import enforcement
    from scripts import install

    _quiet_daemon(monkeypatch, install)
    state = install.AGENTIHOOKS_STATE_DIR
    assert enforcement._delivery_path() == state / "enforcement_delivery_state.json"
    enforcement._save_delivery_state({"live-session": ["rule-a", "rule-b"]})
    (state / "broadcast_delivery_state.json").write_text("{}")
    install._clean_state_dir()
    assert enforcement._load_delivery_state() == {"live-session": ["rule-a", "rule-b"]}
    assert not (state / "broadcast_delivery_state.json").exists()
