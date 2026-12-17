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

FEATURE = "forced-reinstall-restores-old-install"
ROOT = Path(__file__).resolve().parents[1]
KILLED_REINSTALL = """
import os, signal, sys
from pathlib import Path
from scripts import reinstall_snapshot as snapshot
state, claude = Path(sys.argv[1]), Path(sys.argv[2])
def work():
    for path in snapshot.targets(claude, state):
        snapshot._remove(path)
    os.kill(os.getpid(), signal.SIGKILL)
snapshot.run(state, work, claude)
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


def _picture(install: ModuleType) -> dict[str, tuple[str, object]]:
    seen: dict[str, tuple[str, object]] = {}
    for root in (install.CLAUDE_HOME, install.AGENTIHOOKS_STATE_DIR):
        for path in sorted(root.rglob("*")):
            if path.name.startswith("reinstall-snapshot") or path.name == "state.json.bak":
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


@pytest.mark.feature(FEATURE)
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
        sys.exit(1)

    with pytest.raises(SystemExit):
        run_init(_forced_init(monkeypatch, install, installed), install)
    assert _picture(install) == before
    assert not reinstall_snapshot.snapshot_dir(install.AGENTIHOOKS_STATE_DIR).exists()


@pytest.mark.feature(FEATURE)
def test_a_killed_forced_reinstall_is_put_back_by_the_next_hook(tmp_path: Path) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence
    from scripts import install, reinstall_snapshot

    _old_install(install, tmp_path)
    before = _picture(install)
    state, claude = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME
    killed = subprocess.run(
        [sys.executable, "-c", KILLED_REINSTALL, str(state), str(claude)], cwd=ROOT, capture_output=True, check=False
    )
    assert killed.returncode == -9
    assert not (claude / "settings.json").exists()
    assert (reinstall_snapshot.snapshot_dir(state) / "manifest.json").exists()

    payload = {"hook_event_name": "Notification", "session_id": "after-kill"}
    with (
        patch.object(hook_manager.sys, "stdin", io.StringIO(json.dumps(payload))),
        patch.object(hook_manager.os, "_exit", side_effect=hook_manager.sys.exit),
        patch.dict(hook_manager.EVENT_HANDLERS, {"Notification": Mock()}),
        patch.object(claim_fence, "check", return_value=None),
        pytest.raises(SystemExit),
    ):
        hook_manager.main()
    assert _kept(install, before) == before
    assert not reinstall_snapshot.snapshot_dir(state).exists()


@pytest.mark.feature(FEATURE)
def test_a_live_forced_reinstall_is_not_restored_under_it(tmp_path: Path) -> None:
    from scripts import install, reinstall_snapshot
    from scripts.platform_compat import file_lock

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


@pytest.mark.feature(FEATURE)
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
