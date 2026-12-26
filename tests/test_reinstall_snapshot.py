import io
import json
import os
import subprocess
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
KILLED_REINSTALL = """
import os, signal, sys
from pathlib import Path
from scripts import reinstall_snapshot as snapshot
state, claude, step = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
snapshot._running_daemon = lambda: None
copy, calls = snapshot._copy, []
def dying_copy(source, destination):
    calls.append(source)
    if len(calls) == 2:
        os.kill(os.getpid(), signal.SIGKILL)
    copy(source, destination)
def clean():
    for path in snapshot.targets(claude, state):
        snapshot._remove(path)
    os.kill(os.getpid(), signal.SIGKILL)
if step != "clean":
    snapshot._copy = dying_copy
if step == "restore":
    snapshot.recover(state)
else:
    snapshot.run(state, clean, claude)
"""


def _old_install(install: ModuleType, tmp_path: Path) -> None:
    claude, state = install.CLAUDE_HOME, install.AGENTIHOOKS_STATE_DIR
    source = tmp_path / "bundle" / "skills" / "demo"
    source.mkdir(parents=True)
    (claude / "skills").mkdir(parents=True)
    (claude / "skills" / "demo").symlink_to(source)
    install._state_record_link(claude / "skills" / "demo", source, "skill")
    install._save_state({**install._load_state(), "installed_at": "old"})
    (claude / "settings.json").write_text(json.dumps({install.MANAGED_BY_KEY: install.MANAGED_BY_VALUE, "env": {}}))
    (state / "prod_bypass").mkdir()
    (state / "prod_bypass" / "session.flag").write_text("1")
    (claude / "agents").symlink_to(source.parent)


def _picture(install: ModuleType) -> dict[str, tuple[str, object]]:
    seen: dict[str, tuple[str, object]] = {}
    for root in (install.CLAUDE_HOME, install.AGENTIHOOKS_STATE_DIR):
        for path in sorted(root.rglob("*")):
            if any(part.startswith("reinstall-") for part in path.parts) or path.name in (
                "state.json.bak",
                "sync.lock",
            ):
                continue
            if path.is_symlink():
                seen[str(path)] = ("link", os.readlink(path))
            elif path.is_file():
                seen[str(path)] = ("file", path.read_bytes())
    return seen


def _kept(install: ModuleType, before: dict[str, tuple[str, object]]) -> dict[str, tuple[str, object] | None]:
    after = _picture(install)
    return {path: after.get(path) for path in before}


def _quiet_daemon(monkeypatch: pytest.MonkeyPatch, install: ModuleType) -> None:
    monkeypatch.setattr(install, "_mcp_daemon_module", lambda: SimpleNamespace(stop=lambda: False))
    monkeypatch.setattr("scripts.reinstall_snapshot._running_daemon", lambda: None)


def _forced_init(
    monkeypatch: pytest.MonkeyPatch, install: ModuleType, installed: Callable[[Namespace], None]
) -> Namespace:
    from scripts import herdr_setup
    from scripts.swarm_ledger import ledger_ca

    monkeypatch.setattr(install, "cmd_init_unified", installed)
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_resolve_profile_chain", lambda name: [(name, None)])
    monkeypatch.setattr(herdr_setup, "init_step", lambda *args: None)
    monkeypatch.setattr(ledger_ca, "install", lambda: "")
    return Namespace(
        init_profile="default",
        init_settings_profile=None,
        init_target="claude",
        with_copilot=False,
        verbose=False,
        init_herdr="no",
        force=True,
        bundle=None,
        user_bundle=None,
        link_profile=[],
    )


def _hook(hook_manager: ModuleType, claim_fence: ModuleType) -> Mock:
    handler = Mock()
    payload = {"hook_event_name": "Notification", "session_id": "after-kill"}
    with (
        patch.object(hook_manager.sys, "stdin", io.StringIO(json.dumps(payload))),
        patch.object(hook_manager.os, "_exit", side_effect=hook_manager.sys.exit),
        patch.dict(hook_manager.EVENT_HANDLERS, {"Notification": handler}),
        patch.object(claim_fence, "check", return_value=None),
        pytest.raises(SystemExit),
    ):
        hook_manager.main()
    return handler


def _killed(install: ModuleType, step: str) -> int:
    state, claude = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME
    command = [sys.executable, "-c", KILLED_REINSTALL, str(state), str(claude), step]
    return subprocess.run(command, cwd=ROOT, capture_output=True, check=False).returncode


def _cleaned(install: ModuleType) -> None:
    from scripts import reinstall_snapshot

    state, claude = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME
    reinstall_snapshot._take(state, reinstall_snapshot.targets(claude, state))
    for path in reinstall_snapshot.targets(claude, state):
        reinstall_snapshot._remove(path)


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_forced_init_that_exits_after_the_clean_step_puts_the_old_install_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import install, reinstall_snapshot
    from scripts.init_reporter import run_init

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    before = _picture(install)

    def installed(args: Namespace) -> None:
        install._clean_state_dir()
        assert not (install.CLAUDE_HOME / "settings.json").exists()
        assert not (install.AGENTIHOOKS_STATE_DIR / "prod_bypass").exists()
        raise SystemExit(1)

    with pytest.raises(SystemExit):
        run_init(_forced_init(monkeypatch, install, installed), install)
    assert _picture(install) == before
    assert not reinstall_snapshot.snapshot_dir(install.AGENTIHOOKS_STATE_DIR).exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_killed_forced_reinstall_is_put_back_by_the_next_hook(tmp_path: Path) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence
    from scripts import install, reinstall_snapshot

    _old_install(install, tmp_path)
    before = _picture(install)
    state, claude = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME
    killed = subprocess.run(
        [sys.executable, "-c", KILLED_REINSTALL, str(state), str(claude), "clean"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    assert killed.returncode == -9
    assert not (claude / "settings.json").exists()
    assert (reinstall_snapshot.snapshot_dir(state) / "manifest.json").exists()

    assert _hook(hook_manager, claim_fence).called
    assert _kept(install, before) == before
    assert not reinstall_snapshot.snapshot_dir(state).exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_live_forced_reinstall_is_not_restored_under_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot
    from scripts.platform_compat import file_lock

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    before = _picture(install)
    state, claude = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME
    reinstall_snapshot._take(state, reinstall_snapshot.targets(claude, state))
    (claude / "settings.json").unlink()
    with file_lock(state / "reinstall-snapshot.lock"):
        assert reinstall_snapshot.recover(state) == 0
        assert not (claude / "settings.json").exists()
    assert reinstall_snapshot.recover(state) > 0
    assert _picture(install) == before


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_finished_forced_init_leaves_no_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot
    from scripts.init_reporter import run_init

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)

    def installed(args: Namespace) -> None:
        install._clean_state_dir()
        install._save_state({"installed_at": "new"})

    run_init(_forced_init(monkeypatch, install, installed), install)
    state = install.AGENTIHOOKS_STATE_DIR
    assert not reinstall_snapshot.snapshot_dir(state).exists()
    assert install._load_state()["installed_at"] == "new"
    assert not (install.CLAUDE_HOME / "settings.json").exists()
    assert reinstall_snapshot.recover(state) == 0


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_bad_manifest_or_failing_restore_still_lets_the_hook_reach_its_handler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence
    from scripts import install, reinstall_snapshot

    root = reinstall_snapshot.snapshot_dir(install.AGENTIHOOKS_STATE_DIR)
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("{not json")
    assert _hook(hook_manager, claim_fence).called
    assert (root / "manifest.broken").exists()
    assert not (root / "manifest.json").exists()

    def failing(state_dir: Path) -> int:
        raise RuntimeError("restore broke")

    monkeypatch.setattr(reinstall_snapshot, "recover", failing)
    assert _hook(hook_manager, claim_fence).called


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_missing_item_leaves_the_current_files_untouched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state = install.AGENTIHOOKS_STATE_DIR
    _cleaned(install)
    (install.CLAUDE_HOME / "settings.json").write_text("{}")
    reinstall_snapshot._remove(reinstall_snapshot.snapshot_dir(state) / "items" / "0")
    now = _picture(install)
    assert reinstall_snapshot.recover(state) == 0
    assert _picture(install) == now
    assert (reinstall_snapshot.snapshot_dir(state) / "manifest.broken").exists()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_kill_while_the_snapshot_is_written_restores_nothing_and_harms_nothing(tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot

    _old_install(install, tmp_path)
    before = _picture(install)
    state = install.AGENTIHOOKS_STATE_DIR
    assert _killed(install, "take") == -9
    assert not (reinstall_snapshot.snapshot_dir(state) / "manifest.json").exists()
    assert reinstall_snapshot.recover(state) == 0
    assert _picture(install) == before


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_kill_during_the_restore_is_finished_by_the_next_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    before = _picture(install)
    _cleaned(install)
    assert _killed(install, "restore") == -9
    assert (reinstall_snapshot.snapshot_dir(install.AGENTIHOOKS_STATE_DIR) / "manifest.json").exists()
    assert _hook(hook_manager, claim_fence).called
    assert _kept(install, before) == before
    displaced = reinstall_snapshot.displaced_dir(install.AGENTIHOOKS_STATE_DIR)
    assert not [path for path in displaced.rglob("*") if path.is_file() or path.is_symlink()]


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_daemon_start_that_raises_still_discards_and_reaches_the_handler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence
    from scripts import install, mcp_daemon, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    daemon = {"transport": "http", "python": sys.executable, "cwd": str(ROOT)}
    monkeypatch.setattr(reinstall_snapshot, "_running_daemon", lambda: daemon)
    _old_install(install, tmp_path)
    before = _picture(install)
    _cleaned(install)

    def refused(*args: object, **kwargs: object) -> None:
        raise OSError("daemon start refused")

    monkeypatch.setattr(reinstall_snapshot.subprocess, "Popen", refused)
    assert _hook(hook_manager, claim_fence).called
    state = install.AGENTIHOOKS_STATE_DIR
    assert not (reinstall_snapshot.snapshot_dir(state) / "manifest.json").exists()
    assert _kept(install, before) == before
    assert "daemon start refused" in (state / "logs" / "reinstall-restore.log").read_text()

    monkeypatch.setattr(mcp_daemon, "ensure_running", refused)
    reinstall_snapshot.start_daemon(state, daemon)
    assert (state / "logs" / "reinstall-restore.log").read_text().count("daemon start refused") == 2


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_files_changed_after_the_kill_end_up_in_the_displaced_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import install, reinstall_snapshot

    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    old = (install.CLAUDE_HOME / "settings.json").read_text()
    state = install.AGENTIHOOKS_STATE_DIR
    _cleaned(install)
    (install.CLAUDE_HOME / "settings.json").write_text('{"operator": "edit"}')
    assert reinstall_snapshot.recover(state) > 0
    assert (install.CLAUDE_HOME / "settings.json").read_text() == old
    displaced = reinstall_snapshot.displaced_dir(state)
    [folder] = list(displaced.iterdir())
    [kept] = list(folder.glob("*-settings.json"))
    assert kept.read_text() == '{"operator": "edit"}'
    assert displaced.stat().st_mode & 0o777 == 0o700
    assert folder.stat().st_mode & 0o777 == 0o700


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_busy_reinstall_lock_stops_init_with_its_holder_named(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import install, reinstall_snapshot
    from scripts.init_reporter import run_init

    monkeypatch.setattr(reinstall_snapshot, "LOCK_WAIT_S", 0.2)
    with reinstall_snapshot._held(install.AGENTIHOOKS_STATE_DIR, 0):
        with pytest.raises(SystemExit, match=f"another agentihooks reinstall holds .*pid {os.getpid()}"):
            run_init(Namespace(force=False), install)


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_running_daemon_is_recorded_and_started_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import install, mcp_daemon, reinstall_snapshot

    state = install.AGENTIHOOKS_STATE_DIR
    monkeypatch.setattr(
        mcp_daemon,
        "status",
        lambda: SimpleNamespace(running=True, live_transport="", configured_transport="http"),
    )
    monkeypatch.setattr(mcp_daemon, "read_pidfile", lambda: {"argv": ["/venv/bin/python", "-m", "hooks.mcp"]})
    daemon = reinstall_snapshot._running_daemon()
    assert daemon is not None
    assert daemon == {
        "transport": "http",
        "python": "/venv/bin/python",
        "cwd": str(Path(mcp_daemon.__file__).resolve().parents[1]),
    }
    started: list[tuple[str, str, str, bool]] = []

    def ensure_running(transport: str, python: str, cwd: str, *, restart: bool) -> SimpleNamespace:
        started.append((transport, python, cwd, restart))
        return SimpleNamespace(detail="started", running=True)

    monkeypatch.setattr(mcp_daemon, "ensure_running", ensure_running)
    reinstall_snapshot.start_daemon(state, daemon)
    assert started == [("http", "/venv/bin/python", daemon["cwd"], False)]
    assert '"daemon": "started"' in (state / "logs" / "reinstall-restore.log").read_text()


@pytest.mark.feature("forced-reinstall-restores-old-install")
def test_a_platform_without_fcntl_runs_the_reinstall_unlocked(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import install, reinstall_snapshot

    monkeypatch.setattr(reinstall_snapshot, "fcntl", None)
    ran: list[bool] = []
    assert reinstall_snapshot.run(install.AGENTIHOOKS_STATE_DIR, lambda: ran.append(True)) == 0
    assert ran == [True]
    assert not (install.AGENTIHOOKS_STATE_DIR / "reinstall-snapshot.lock").exists()
