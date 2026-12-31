from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from hooks.lifecycle import run
from hooks.lifecycle.liveness import Snapshot
from scripts import owned_exec, owned_launches, platform_compat


@pytest.mark.feature("owned-resource-provenance")
def test_default_registry_ignores_disposable_configuration_and_private_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = tmp_path / "account"
    private = tmp_path / "private"
    monkeypatch.delenv("AGENTIHOOKS_OWNED_REGISTRY_HOME")
    monkeypatch.setattr(owned_launches, "account_home", lambda: account, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: private))
    monkeypatch.setenv("HOME", str(private))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "temporary-config"))
    assert owned_launches.state_home() == account / ".agentihooks"


@pytest.mark.feature("owned-resource-provenance")
def test_explicit_registry_root_survives_configuration_and_home_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "temporary-config"))
    assert owned_launches.state_home() == registry
    assert owned_launches.state_home(tmp_path / "explicit") == tmp_path / "explicit"


@pytest.mark.parametrize("value", ["", "relative-registry"])
@pytest.mark.feature("owned-resource-provenance")
def test_invalid_registry_override_fails_closed(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", value)
    with pytest.raises(ValueError, match="absolute"):
        owned_launches.state_home()


@pytest.mark.feature("owned-resource-provenance")
def test_posix_account_home_ignores_home_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    monkeypatch.setenv("HOME", str(tmp_path / "private"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path / "account")))
    assert platform_compat.account_home() == tmp_path / "account"


@pytest.mark.feature("owned-resource-provenance")
def test_windows_account_home_uses_userprofile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "account"))
    monkeypatch.setenv("HOME", str(tmp_path / "private"))
    assert platform_compat.account_home() == tmp_path / "account"


@pytest.mark.feature("owned-resource-provenance")
def test_fresh_wrapper_claims_in_the_reserved_registry_despite_private_target_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "parent-config"))
    argv, env = owned_exec.command(
        [sys.executable, "-c", "pass"],
        kind="bounded-child",
        env=dict(os.environ) | {"HOME": str(tmp_path / "private"), "AGENTIHOOKS_HOME": str(tmp_path / "child-config")},
        stdio=False,
    )
    assert env["AGENTIHOOKS_OWNED_HOME"] == str(registry)
    subprocess.run(argv, env=env, check=True, timeout=30)
    [record] = owned_launches.read_records(registry)
    assert record["phase"] == "running" and record["identity"]["pid"] > 0
    assert not (tmp_path / "child-config" / "owned-launches").exists()


@pytest.mark.feature("owned-resource-provenance")
def test_fresh_target_keeps_its_reserved_registry_when_its_environment_is_filtered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    argv, env = owned_exec.command(
        [sys.executable, "-c", 'import os; print(os.environ.get("AGENTIHOOKS_OWNED_REGISTRY_HOME", ""))'],
        kind="bounded-child",
        env={"HOME": str(tmp_path / "private")},
        stdio=False,
    )
    result = subprocess.run(argv, env=env, capture_output=True, text=True, check=True, timeout=30)
    assert result.stdout.strip() == str(registry)


@pytest.mark.parametrize("scope_matches", [True, False])
@pytest.mark.feature("owned-resource-provenance")
def test_default_sweep_finds_durable_records_and_preserves_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope_matches: bool
) -> None:
    registry, config = tmp_path / "registry", tmp_path / "config"
    owner = tmp_path / "owner"
    owner.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(config))
    monkeypatch.setattr(run, "state_home", lambda: config)
    record_id = owned_launches.prepare_process("bounded-child", owner_directory=owner)
    scope = str(owner if scope_matches else tmp_path / "other")
    report = run.sweep([], Snapshot("boot", 100, 100), scope=scope)
    assert [row["id"] for row in report["owned_resources"]["records"]] == ([record_id] if scope_matches else [])
    assert (registry / "gc.lock").exists()
    assert (config / "gc-last.json").exists()
    assert owned_launches.read_records(config) == []


@pytest.mark.feature("owned-resource-provenance")
def test_default_sweeps_share_the_registry_lock_across_configurations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    registry.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    with (registry / "gc.lock").open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("one", "two"):
            monkeypatch.setattr(run, "state_home", lambda: tmp_path / name)
            assert run.sweep([], Snapshot("boot", 100, 100)) == {"skipped": "another sweep is running"}


@pytest.mark.feature("owned-resource-provenance")
def test_default_sweep_still_respects_its_configuration_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry, config = tmp_path / "registry", tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(run, "state_home", lambda: config)
    with (config / "gc.lock").open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run.sweep([], Snapshot("boot", 100, 100)) == {"skipped": "another sweep is running"}


@pytest.mark.feature("owned-resource-provenance")
def test_explicit_sweep_home_remains_isolated_from_machine_records_and_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry, isolated = tmp_path / "registry", tmp_path / "isolated"
    registry.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    owned_launches.prepare_process("bounded-child", owner_pid=os.getpid(), home=registry)
    with (registry / "gc.lock").open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = run.sweep([], Snapshot("boot", 100, 100), home=isolated, scope=str(isolated))
    assert report["owned_resources"]["records"] == []
    assert len(owned_launches.read_records(registry)) == 1
    assert (isolated / "gc.lock").exists()


@pytest.mark.feature("owned-resource-provenance")
def test_daemon_reserves_in_the_shared_registry_before_spawn_with_private_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import mcp_daemon

    registry, config, private = tmp_path / "registry", tmp_path / "config", tmp_path / "private"
    config.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(config))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: private))

    def spawn(*args: Any, **kwargs: Any) -> NoReturn:
        [record] = owned_launches.read_records(registry)
        assert record["identity"] is None
        assert record["owner"]["path"] == str(config)
        assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(registry)
        raise OSError("stop before spawn")

    monkeypatch.setattr(mcp_daemon.subprocess, "Popen", spawn)
    with pytest.raises(OSError, match="stop before spawn"):
        mcp_daemon._spawn_detached(sys.executable, "http", str(tmp_path))


@pytest.mark.feature("owned-resource-provenance")
def test_async_worker_and_intermediate_reserve_in_shared_registry_before_fork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import _async

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "private"))

    def fork() -> int:
        records = owned_launches.read_records(registry)
        assert sorted(row["kind"] for row in records) == ["bounded-child", "hook-helper"]
        assert all(row["identity"] is None for row in records)
        return 99999999

    monkeypatch.setattr(os, "fork", fork)
    monkeypatch.setattr(os, "waitpid", lambda *_: (99999999, 0))
    _async.fork_and_call(print, "job", timeout_sec=60, task_name="registry-proof")
    assert len(owned_launches.read_records(registry)) == 2
