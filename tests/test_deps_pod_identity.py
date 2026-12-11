import json
import socket
from pathlib import Path
from unittest.mock import Mock

import fakeredis
import pytest

from scripts import deps_preflight, skill_links
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import Scheduler
from scripts.swarm_v2.herdr import operator_setup


@pytest.fixture
def preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    manifest, stamp = tmp_path / "deps.json", tmp_path / "deps.stamp"
    manifest.write_text('{"deps": []}')
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [manifest])
    monkeypatch.setattr(deps_preflight, "_stamp", lambda: stamp)
    monkeypatch.setattr(deps_preflight, "install_declared", Mock())
    monkeypatch.setattr(deps_preflight, "refresh_codex_wrapper", Mock())
    monkeypatch.setattr(skill_links, "repair", Mock())
    monkeypatch.setattr(socket, "gethostname", lambda: "old-pod")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "proof-hive")
    monkeypatch.setattr(deps_preflight.time, "time", lambda: 100_000.0)
    return manifest, stamp


@pytest.mark.parametrize(
    ("hive", "hostname", "fresh"),
    [
        ("proof-hive", "old-pod", True),
        ("proof-hive", "new-pod", False),
        ("proof-hive", None, False),
        ("proof-hive", "", False),
        ("", None, True),
        ("", "new-pod", True),
    ],
)
@pytest.mark.feature("hive-stamp-identity-reset")
def test_stamp_identity_cache_rules(
    preflight: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, hive: str, hostname: str | None, fresh: bool
) -> None:
    manifest, stamp = preflight
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", hive)
    record = {"manifest_sha": deps_preflight._sha(manifest), "ok_at": 100_000.0, "failed": []}
    if hostname is not None:
        record["hostname"] = hostname
    stamp.write_text(json.dumps(record))

    assert deps_preflight.stamp_fresh(manifest) is fresh


@pytest.mark.feature("hive-stamp-identity-reset")
def test_desktop_legacy_stamp_remains_fresh_without_hive_identity(
    preflight: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, stamp = preflight
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID")
    stamp.write_text(json.dumps({"manifest_sha": deps_preflight._sha(manifest), "ok_at": 100_000.0, "failed": []}))

    assert deps_preflight.stamp_fresh(manifest)


@pytest.mark.feature("hive-stamp-identity-reset")
def test_replacement_ensure_rebuilds_both_terminal_jobs_under_current_hostname(
    preflight: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, stamp = preflight
    state = RedisStateStore(fakeredis.FakeRedis(decode_responses=True), "scheduler-proof")
    root, units = tmp_path / "home", tmp_path / "units"
    address = "swarm.example:6379"
    dep = deps_preflight.Dep("terminal", "pip", ())
    checks: list[str] = []
    installed: list[str] = []
    start = Mock()

    def satisfied(candidate: deps_preflight.Dep) -> bool:
        assert candidate == dep
        checks.append(socket.gethostname())
        return operator_setup.installed(root, address, units, Scheduler(state))

    def fix(candidate: deps_preflight.Dep) -> tuple[bool, int, str]:
        assert candidate == dep
        installed.append(socket.gethostname())
        operator_setup.install(root, address, units, scheduler=Scheduler(state), start=start)
        return True, 0, ""

    monkeypatch.setattr(deps_preflight, "declared", lambda paths: [dep])
    monkeypatch.setattr(deps_preflight, "satisfied", satisfied)
    monkeypatch.setattr(deps_preflight, "_fix", fix)
    assert deps_preflight.ensure(quiet=True) == 0
    old = json.loads((root / operator_setup.FOLDER / "schedule.json").read_text())
    old_stamp = json.loads(stamp.read_text())
    old_machine = Scheduler(state)
    assert operator_setup.installed(root, address, units, old_machine)
    assert deps_preflight.stamp_fresh(manifest)
    assert deps_preflight.ensure(quiet=True) == 0
    assert checks == installed == ["old-pod"]

    monkeypatch.setattr(socket, "gethostname", lambda: "new-pod")
    current = Scheduler(state)
    assert current.key("entries") != old_machine.key("entries")
    assert all(current.get(old[name]) is None for name in ("refresh", "sync"))
    assert not operator_setup.installed(root, address, units, current)
    assert deps_preflight.ensure(quiet=True) == 0

    record = json.loads((root / operator_setup.FOLDER / "schedule.json").read_text())
    assert checks == installed == ["old-pod", "new-pod"]
    assert record["payload"] == old["payload"]
    for name, delay in (("refresh", 900), ("sync", 15)):
        assert record[name] != old[name]
        entry = current.get(record[name])
        assert entry is not None
        assert entry.state == "active"
        assert entry.record["owner"] == operator_setup.OWNER
        assert entry.record["delay"] == delay
        assert entry.record["slots"][0]["reference"] == f"scripts.swarm_v2.herdr.operator_setup:{name}"
    assert len(current.document()["entries"]) == 2
    assert operator_setup.installed(root, address, units, current)
    assert json.loads(stamp.read_text()) == {**old_stamp, "hostname": "new-pod"}
    assert deps_preflight.stamp_fresh(manifest)
    assert deps_preflight.ensure(quiet=True) == 0
    assert json.loads((root / operator_setup.FOLDER / "schedule.json").read_text()) == record
    assert checks == installed == ["old-pod", "new-pod"]
    assert start.call_count == 2
