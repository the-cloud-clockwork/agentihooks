from contextlib import nullcontext
from pathlib import Path

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.feature_checks import start_quota_unblocked
from scripts.feature_checks.registered import start_quota_unblocked as registered
from scripts.routing import master_account

pytestmark = pytest.mark.unit


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_the_fresh_session_check_holds_on_the_installed_code() -> None:
    assert registered.check() is True


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_the_check_fails_once_a_reader_waits_for_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_quota_unblocked, "WAIT_S", 0.2)
    read = balancer.cached_observations

    def behind_the_probe(*, cache_file: Path) -> list[tuple[float, balancer.ProbeResult]]:
        with balancer._probe_lock(cache_file):
            return read(cache_file=cache_file)

    monkeypatch.setattr(balancer, "cached_observations", behind_the_probe)

    assert start_quota_unblocked.kept() is False


@pytest.mark.feature("quota-check-reader-cleanup")
@pytest.mark.parametrize("collection_fails", [False, True])
def test_the_check_joins_a_late_writer_before_removing_its_folder(
    monkeypatch: pytest.MonkeyPatch, collection_fails: bool
) -> None:
    from collections.abc import Iterator
    from contextlib import contextmanager
    from threading import Event, Thread

    release = Event()
    finished = Event()
    readers: list[Thread] = []
    ended_before_cleanup: list[bool] = []
    temporary_directory = start_quota_unblocked.tempfile.TemporaryDirectory
    read = balancer.cached_observations
    collect = balancer.collect_results

    class LateReader(Thread):
        def join(self, timeout: float | None = None) -> None:
            if self not in readers:
                readers.append(self)
            if timeout is None:
                release.set()
            super().join(timeout)

    def late_writer(*, cache_file: Path) -> list[tuple[float, balancer.ProbeResult]]:
        release.wait()
        try:
            return read(cache_file=cache_file)
        finally:
            finished.set()

    @contextmanager
    def watched_folder() -> Iterator[str]:
        with temporary_directory() as home:
            try:
                yield home
            finally:
                ended_before_cleanup.append(finished.is_set())
                release.set()
                for reader in readers:
                    Thread.join(reader)

    def collecting(
        credentials: list[balancer.Credential], *, refresh: bool, environ: dict[str, str], cache_file: Path
    ) -> tuple[list[balancer.ProbeResult], str]:
        result = collect(credentials, refresh=refresh, environ=environ, cache_file=cache_file)
        if collection_fails:
            raise ValueError("collection failed after probing")
        return result

    monkeypatch.setattr(start_quota_unblocked, "WAIT_S", 0)
    monkeypatch.setattr(start_quota_unblocked, "Thread", LateReader)
    monkeypatch.setattr(start_quota_unblocked.tempfile, "TemporaryDirectory", watched_folder)
    monkeypatch.setattr(balancer, "cached_observations", late_writer)
    monkeypatch.setattr(balancer, "collect_results", collecting)

    if collection_fails:
        with pytest.raises(ValueError, match="collection failed after probing"):
            start_quota_unblocked._read_during_probe()
    else:
        assert start_quota_unblocked._read_during_probe() is False
    assert ended_before_cleanup == [True]


@pytest.mark.feature("hive-start-quota-one-read")
def test_the_check_fails_once_the_live_masters_are_looked_up_for_each_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_account, "one_reading", nullcontext)

    assert start_quota_unblocked.kept() is False
