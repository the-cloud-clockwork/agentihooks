"""The hive daemon keeps beating when the shared settings catalog cannot be read from OpenBao."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts import master_claude_login, openbao_kv
from scripts.hive import config, daemon, registry
from scripts.hive.bundle_origin import SETTINGS_PATH

CATALOG = {"SHARED_SETTING": "value"}


def _unavailable(bao: object, path: str) -> tuple[dict[str, str], int]:
    raise openbao_kv.OpenBaoError(0, "connection refused")


def _forbidden(bao: object, path: str) -> tuple[dict[str, str], int]:
    raise openbao_kv.OpenBaoError(403, "permission denied")


def _missing(bao: object, path: str) -> tuple[dict[str, str], int]:
    return {}, 0


def _drive(
    monkeypatch: pytest.MonkeyPatch, read: Callable[[object, str], tuple[dict[str, str], int]], beats: int
) -> tuple[Any, object, list[tuple[object, str]], list[int]]:
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    bao = object()
    reads: list[tuple[object, str]] = []
    finished: list[int] = []
    waits = [0]
    real_finished = registry.finished

    def record_read(client: object, path: str) -> tuple[dict[str, str], int]:
        reads.append((client, path))
        return read(client, path)

    def record_finished(client: Any, hive_id: str, now_ms: int) -> None:
        finished.append(now_ms)
        real_finished(client, hive_id, now_ms)

    def wait(*args: Any, **kwargs: Any) -> None:
        waits[0] += 1
        if waits[0] >= beats:
            raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda helpers, args: None)
    monkeypatch.setattr(daemon, "hive_id", lambda: "machine")
    monkeypatch.setattr(daemon, "timer_state", lambda waiter: waiter)
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (worker, attempted_at))
    monkeypatch.setattr(
        daemon.master_login_recovery, "start", lambda environ, worker, attempted_at: (worker, attempted_at)
    )
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda bundled, now, environ: bundled)
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon, "_master_login_inventory", lambda: [])
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "signed_in", lambda: "")
    monkeypatch.setattr(config, "_deps", lambda: [])
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: bao)
    monkeypatch.setattr(openbao_kv, "read", record_read)
    monkeypatch.setattr(registry, "finished", record_finished)
    monkeypatch.setenv("SHARED_SETTING", "value")
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    return redis, bao, reads, finished


@pytest.mark.feature("hive-daemon-survives-catalog-read")
@pytest.mark.parametrize(
    ("read", "error"),
    [
        (_unavailable, "OpenBaoError: OpenBao request failed: connection refused"),
        (_forbidden, "OpenBaoError: OpenBao HTTP 403: permission denied"),
        (_missing, "HiveError: the shared settings catalog is missing"),
    ],
    ids=["unavailable", "forbidden", "missing"],
)
def test_the_daemon_keeps_beating_and_publishes_nothing_while_the_catalog_read_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    read: Callable[[object, str], tuple[dict[str, str], int]],
    error: str,
) -> None:
    redis, bao, reads, finished = _drive(monkeypatch, read, beats=3)
    assert len(finished) == 3
    assert reads == [(bao, SETTINGS_PATH)] * 3
    assert config.read(redis, "machine") is None
    assert registry.show(redis, "machine") is not None
    line = f"hive config snapshot unpublished ({error}); retrying next beat\n"
    assert capsys.readouterr().err.count(line) == 3


@pytest.mark.feature("hive-daemon-survives-catalog-read")
def test_the_snapshot_publishes_once_the_catalog_read_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([_unavailable, _forbidden, lambda bao, path: (CATALOG, 4)])

    def read(bao: object, path: str) -> tuple[dict[str, str], int]:
        return next(answers)(bao, path)

    redis, bao, reads, finished = _drive(monkeypatch, read, beats=3)
    assert len(finished) == 3
    assert len(reads) == 3
    published = config.read(redis, "machine")
    assert published is not None
    assert "SHARED_SETTING" in published["settings"]
