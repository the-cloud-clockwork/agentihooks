"""A refused shared settings catalog read is listed on the hive record's daemon write failures until a good read."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts import openbao_kv
from scripts.hive import config, registry
from scripts.hive.daemon_failures import WriteFailures
from tests.hive.test_daemon_catalog_read import CATALOG, _drive, _forbidden, _missing, _unavailable


def _failures(redis: Any) -> list[dict[str, Any]]:
    stored = registry.show(redis, "machine")
    assert stored is not None
    return stored.get("daemon_write_failures", [])


def _good(bao: object, path: str) -> tuple[dict[str, str], int]:
    return CATALOG, 4


@pytest.mark.feature("hive-catalog-failure-recorded")
def test_a_refused_catalog_read_keeps_the_beat_step_clear_and_publishes_no_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = _drive(monkeypatch, _forbidden, beats=4)
    assert [failure for failure in _failures(drive["redis"]) if failure["step"] == "beat"] == []
    assert config.read(drive["redis"], "machine") is None


@pytest.mark.feature("hive-catalog-failure-recorded")
@pytest.mark.parametrize(
    ("read", "error"),
    [
        (_unavailable, "OpenBaoError: OpenBao request failed: connection refused"),
        (_forbidden, "OpenBaoError: OpenBao HTTP 403: permission denied"),
        (_missing, "HiveError: the shared settings catalog is missing"),
    ],
    ids=["unavailable", "forbidden", "missing"],
)
def test_a_refused_catalog_read_is_listed_on_the_hive_record(
    monkeypatch: pytest.MonkeyPatch, read: Callable[[object, str], tuple[dict[str, str], int]], error: str
) -> None:
    drive = _drive(monkeypatch, read, beats=4)
    assert _failures(drive["redis"]) == [{"step": "config", "error": error, "count": 3}]


@pytest.mark.feature("hive-catalog-failure-recorded")
def test_the_catalog_failure_clears_on_the_next_good_read(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([_forbidden, _forbidden, _good, _good])

    def read(bao: object, path: str) -> tuple[dict[str, str], int]:
        return next(answers)(bao, path)

    drive = _drive(monkeypatch, read, beats=4)
    assert _failures(drive["redis"]) == []
    assert config.read(drive["redis"], "machine") is not None


@pytest.mark.feature("hive-catalog-failure-recorded")
def test_settle_records_counts_and_clears_one_named_step() -> None:
    writes = WriteFailures()
    writes.settle("config", None)
    assert writes.active == {}
    assert not writes.dirty
    writes.settle("config", openbao_kv.OpenBaoError(403, "permission denied"))
    assert writes.active == {
        "config": {"step": "config", "error": "OpenBaoError: OpenBao HTTP 403: permission denied", "count": 1}
    }
    writes.settle("config", registry.HiveError("the shared settings catalog is missing"))
    assert writes.active == {
        "config": {"step": "config", "error": "HiveError: the shared settings catalog is missing", "count": 2}
    }
    assert writes.dirty
    writes.dirty = False
    writes.settle("config", None)
    assert writes.active == {}
    assert writes.dirty
