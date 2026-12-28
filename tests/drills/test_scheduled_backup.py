import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.drills import scheduled_backup as backup
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("jetstream-backup-schedule-chart")


@pytest.fixture
def settings(tmp_path: Path) -> backup.Settings:
    return backup.Settings(
        schedule="* * * * *",
        endpoint="http://object-store:9000",
        bucket="backups",
        prefix="jetstream",
        retention_seconds=86400,
        scratch=tmp_path,
        scratch_bytes=1024,
        url="nats://message-server:4222",
        credentials=None,
        access_key="fixture-access",
        secret_key="fixture-secret",
    )


@pytest.fixture
def state() -> RedisStateStore:
    return RedisStateStore(StoreDouble(), "scheduler")


@pytest.fixture
def client() -> Mock:
    result = Mock()
    result.delete_objects.return_value = {}
    result.get_paginator.return_value.paginate.return_value = []
    return result


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> Mock:
    def capture(server: Any, store: Any, now: float) -> str:
        store.put(b"message payload")
        return store.put(b"archive manifest")

    result = Mock(side_effect=capture)
    monkeypatch.setattr(backup, "capture", result)
    return result


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_real_scheduler_dispatches_configured_backup_without_blocking(
    settings: backup.Settings, state: RedisStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup.Settings, "load", classmethod(lambda cls: settings))
    spawn = Mock()
    monkeypatch.setattr(backup.subprocess, "Popen", spawn)
    scheduler = Scheduler(state, machine="backup-proof")
    entry = backup.ensure(scheduler, now=100)
    assert backup.ensure(scheduler, now=101) == entry
    assert scheduler.run_due(now=121) == 1
    command = spawn.call_args.args[0]
    assert command[1:3] == ["-m", "scripts.drills.scheduled_backup"]
    assert float(command[3]) == 120


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_disabled_and_changed_schedule_remove_previous_registration(
    settings: backup.Settings, state: RedisStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup.Settings, "load", classmethod(lambda cls: settings))
    scheduler = Scheduler(state, machine="backup-proof")
    first = backup.ensure(scheduler, now=100)
    monkeypatch.setattr(backup.Settings, "load", classmethod(lambda cls: replace(settings, schedule="0 * * * *")))
    second = backup.ensure(scheduler, now=101)
    assert first != second
    assert scheduler.get(first).state == "cancelled"
    monkeypatch.setattr(backup.Settings, "load", classmethod(lambda cls: None))
    assert backup.ensure(scheduler, now=102) is None
    assert scheduler.get(second).state == "cancelled"


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_all_archive_objects_precede_completion_manifest(
    settings: backup.Settings, state: RedisStateStore, client: Mock, captured: Mock
) -> None:
    assert backup.run(settings, state, 120, client)
    captured.assert_called_once()
    uploads = [call for call in client.method_calls if call[0] == "upload_file"]
    assert len(uploads) == 2
    assert all(call.args[1] == "backups" for call in uploads)
    assert all(call.args[2].startswith("jetstream/120/") for call in uploads)
    names = [call[0] for call in client.method_calls]
    assert max(index for index, name in enumerate(names) if name == "upload_file") < names.index("put_object")
    final = client.put_object.call_args.kwargs
    assert final["Key"] == "jetstream/120/manifest.json"
    manifest = json.loads(final["Body"])
    assert len(manifest["manifest"]) == 64
    assert manifest["scheduled_at"] == 120
    assert list(settings.scratch.iterdir()) == []


@pytest.mark.parametrize("stage", ["capture", "upload"])
@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_failed_backup_never_publishes_completion_or_prunes(
    settings: backup.Settings, state: RedisStateStore, client: Mock, captured: Mock, stage: str
) -> None:
    if stage == "capture":
        captured.side_effect = RuntimeError("capture failed")
    else:
        client.upload_file.side_effect = RuntimeError("upload failed")
    with pytest.raises(RuntimeError):
        backup.run(settings, state, 120, client)
    client.put_object.assert_not_called()
    client.delete_objects.assert_not_called()
    client.get_paginator.assert_not_called()
    assert list(settings.scratch.iterdir()) == []


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_retention_removes_only_expired_completed_run_prefixes(
    settings: backup.Settings, state: RedisStateStore, client: Mock, captured: Mock
) -> None:
    settings = replace(settings, retention_seconds=60)
    keys = [
        "jetstream/1/objects/aa/object",
        "jetstream/1/manifest.json",
        "jetstream/99/manifest.json",
        "jetstream/120/manifest.json",
        "jetstream/2/objects/incomplete",
        "jetstream/stray/object",
        "elsewhere/1/manifest.json",
    ]
    client.get_paginator.return_value.paginate.return_value = [{"Contents": [{"Key": key} for key in keys]}]
    assert backup.run(settings, state, 120, client)
    removed = {
        item["Key"] for call in client.delete_objects.call_args_list for item in call.kwargs["Delete"]["Objects"]
    }
    assert removed == {"jetstream/1/objects/aa/object", "jetstream/1/manifest.json"}


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_replicas_do_not_repeat_completed_scheduled_occurrence(
    settings: backup.Settings, state: RedisStateStore, client: Mock, captured: Mock
) -> None:
    assert backup.run(settings, state, 120, client)
    assert not backup.run(settings, state, 120, client)
    captured.assert_called_once()
    assert backup.run(settings, state, 180, client)
    assert captured.call_count == 2


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_scratch_is_checked_before_capture(
    settings: backup.Settings, state: RedisStateStore, client: Mock, captured: Mock
) -> None:
    with pytest.raises(ValueError, match="scratch"):
        backup.run(replace(settings, scratch_bytes=2**63), state, 120, client)
    captured.assert_not_called()
    client.upload_file.assert_not_called()


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_scheduler_service_registers_backup_before_dispatch() -> None:
    import ast

    from scripts.scheduler import service

    tree = ast.parse(Path(service.__file__).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert any(ast.unparse(node.func) == "scheduled_backup.ensure" for node in calls)


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_scheduler_child_keeps_backup_settings_and_secret_references() -> None:
    from scripts.scheduler.service import service_environ

    given = {name: "fixture" for name in backup.ENV}
    given["AGENTIHOOKS_BACKUP_CREDENTIALS"] = "/run/secrets/backup-bus/nats.creds"
    kept = service_environ(given)
    assert all(kept.get(name) == value for name, value in given.items())
