"""The fresh session check of the installer answers no once a lock, the byte exact rewrite or the text above is lost."""

import functools
import json
import threading
import time
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import reinstall_snapshot
from scripts.feature_checks import install_record_lock
from scripts.swarm import fresh_proof
from scripts.targets import _common, codex_target, copilot_target

pytestmark = pytest.mark.unit


def _drop_the_text_above(dst: Path, header: str) -> None:
    if dst.exists():
        dst.write_text(header + dst.read_text().partition(header)[2])


@pytest.mark.feature("install-record-lock")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["install-record-lock"] is install_record_lock.held
    assert install_record_lock.held() is True


@pytest.mark.feature("install-record-lock")
def test_the_check_passes_in_this_process_too() -> None:
    assert install_record_lock.played(Path.home()) is True


@pytest.mark.feature("install-record-lock")
def test_the_check_fails_once_an_uninstall_takes_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    monkeypatch.setattr(install, "uninstall_global", install.uninstall_global.__wrapped__)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-record-reader-writes-nothing")
def test_the_check_fails_once_a_reader_writes_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    load = install._load_state

    def load_and_save_the_new_shape() -> dict[str, Any]:
        state: dict[str, Any] = load()
        if state and state != json.loads(install.STATE_JSON.read_text()):
            install._save_state(state)
        return state

    monkeypatch.setattr(install, "_load_state", load_and_save_the_new_shape)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("old-connector-entries-dropped")
def test_the_check_fails_once_an_install_keeps_an_old_connector_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    monkeypatch.setattr(install, "_drop_old_connectors", lambda: None)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-persona-same-bytes")
@pytest.mark.parametrize("target", [codex_target, copilot_target])
def test_the_check_fails_once_a_repeated_install_adds_a_blank_line(
    target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = _common.write_persona

    def without_the_fix(dst: Path, text: str, header: str, footer: str, *, max_bytes: int | None = None) -> str:
        if dst.exists():
            dst.write_text(dst.read_text().replace(footer, f"{footer}\n", 1))
        return write(dst, text, header, footer, max_bytes=max_bytes)

    monkeypatch.setattr(target, "write_persona", without_the_fix)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("update-record-lock")
def test_the_check_fails_once_an_update_takes_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    lock, command = install._sync_lock, threading.current_thread()

    def no_lock_for_the_command(**options: bool) -> AbstractContextManager[None]:
        return nullcontext() if threading.current_thread() is command else lock(**options)

    monkeypatch.setattr(install, "_sync_lock", no_lock_for_the_command)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("herdr-bundle-record-lock")
@pytest.mark.parametrize("name", ["_herdr_choice", "_herdr_apply", "_bundle_link", "_bundle_unlink"])
def test_the_check_fails_once_one_command_takes_no_lock(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    command, runner = getattr(install_record_lock, name), threading.current_thread()

    @functools.wraps(command)
    def without_the_lock(install: Any) -> None:
        lock = install._sync_lock

        def only_for_the_install(**options: bool) -> AbstractContextManager[None]:
            return nullcontext() if threading.current_thread() is runner else lock(**options)

        with patch.object(install, "_sync_lock", only_for_the_install):
            command(install)

    commands = [without_the_lock if one is command else one for one in install_record_lock.COMMANDS]
    monkeypatch.setattr(install_record_lock, "COMMANDS", commands)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-record-lock")
def test_each_command_writes_once_the_install_beside_it_was_refused_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    lock, refused = install._sync_lock, list[bool]()

    @contextmanager
    def told_of_a_refusal(**options: bool) -> Generator[None]:
        try:
            with lock(**options):
                yield
        except BlockingIOError:
            refused.append(threading.current_thread() is not threading.main_thread())
            raise

    monkeypatch.setattr(install, "_sync_lock", told_of_a_refusal)
    assert install_record_lock.played(Path.home()) is True
    assert refused == [True] * (len(install_record_lock.COMMANDS) + 1)


@pytest.mark.feature("every-command-record-lock")
@pytest.mark.parametrize("name", ["_prune_stale_mcp_servers", "_apply_migration"])
def test_the_check_fails_once_a_prune_or_a_migrate_takes_no_lock(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    monkeypatch.setattr(install, name, getattr(install, name).__wrapped__)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("every-command-record-lock")
def test_the_check_fails_once_a_forced_init_takes_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reinstall_snapshot, "reentrant_file_lock", lambda *_a, **_k: nullcontext())
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("every-command-record-lock")
def test_the_check_fails_once_a_forced_init_deletes_the_lock_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reinstall_snapshot, "STATE_FILES", reinstall_snapshot.STATE_FILES | {"sync.lock"})
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-record-lock")
def test_the_check_fails_on_an_uninstall_without_the_lock_beside_a_slow_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install: Any = _common._install_module()
    project = install._install_project_inner

    def slow(arguments: Any) -> None:
        time.sleep(1)
        project(arguments)

    monkeypatch.setattr(install, "uninstall_global", install.uninstall_global.__wrapped__)
    monkeypatch.setattr(install, "_install_project_inner", slow)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-persona-text-above")
@pytest.mark.parametrize("target", [codex_target, copilot_target])
def test_the_check_fails_once_a_repeated_install_drops_the_text_above(
    target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = _common.write_persona

    def without_the_text_above(dst: Path, text: str, header: str, footer: str, *, max_bytes: int | None = None) -> str:
        _drop_the_text_above(dst, header)
        return write(dst, text, header, footer, max_bytes=max_bytes)

    monkeypatch.setattr(target, "write_persona", without_the_text_above)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-persona-text-above")
@pytest.mark.parametrize("target", [codex_target, copilot_target])
def test_the_check_fails_once_an_uninstall_drops_the_text_above(target: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    strip = _common.strip_persona

    def without_the_text_above(dst: Path, header: str, footer: str) -> None:
        _drop_the_text_above(dst, header)
        strip(dst, header, footer)

    monkeypatch.setattr(target, "strip_persona", without_the_text_above)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-record-lock")
def test_the_check_refuses_a_home_that_is_not_the_one_of_its_process(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="given home"):
        install_record_lock.played(tmp_path)
