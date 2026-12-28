"""Of two GitHub rate limit pauses saved at the same time the longer one stays, and a stuck lock holds nobody up."""

import contextlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from scripts.feature_checks import github_pause
from scripts.platform_compat import file_lock
from scripts.swarm import fresh_proof, run_wait
from tests.swarm.test_run_wait_rate_limit import GRAPHQL_RESET, RESET, RUN, github  # noqa: F401

pytestmark = pytest.mark.unit
PAUSE = "github-backoff.json"


@pytest.mark.feature("github-pause-keeps-longer")
def test_the_longer_pause_stays_when_the_shorter_one_saves_last(
    github: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.graphql["reset"] = GRAPHQL_RESET
    real, pause, compared, saved_or_refused = os.replace, time.sleep, Event(), Event()

    def replace(source: str | Path, destination: str | Path) -> None:
        if Path(destination).name == PAUSE and json.loads(Path(source).read_text())["until"] == RESET:
            compared.set()
            assert saved_or_refused.wait(10)
        real(source, destination)

    def sleep(seconds: float) -> None:
        saved_or_refused.set()
        pause(seconds)

    def longer() -> float:
        assert compared.wait(10)
        until = run_wait.hold("graphql")
        saved_or_refused.set()
        return until

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(time, "sleep", sleep)
    with ThreadPoolExecutor(2) as threads:
        held = [threads.submit(run_wait.hold, RUN), threads.submit(longer)]
        assert [hold.result() for hold in held] == [RESET, GRAPHQL_RESET]
    assert json.loads((github.home / PAUSE).read_text()) == {"until": GRAPHQL_RESET}


@pytest.mark.feature("github-pause-keeps-longer")
def test_a_lock_that_never_frees_holds_up_neither_a_read_nor_a_hold(github: SimpleNamespace) -> None:  # noqa: F811
    with ThreadPoolExecutor(1) as threads, file_lock(github.home / "github-backoff.lock"):
        assert threads.submit(run_wait.backing_off).result(timeout=10) is False
        assert threads.submit(run_wait.hold, RUN).result(timeout=10) == RESET
        assert threads.submit(run_wait.backing_off).result(timeout=10) is True


@pytest.mark.feature("github-pause-keeps-longer")
@pytest.mark.parametrize("locked", [True, False])
def test_the_registered_check_fails_once_the_pause_is_saved_without_its_lock(
    monkeypatch: pytest.MonkeyPatch, locked: bool
) -> None:
    if not locked:
        monkeypatch.setattr(run_wait, "file_lock", lambda path, blocking: contextlib.nullcontext())
    assert fresh_proof.CHECKS["github-pause-keeps-longer"] is github_pause.longer_stays
    assert fresh_proof._observe("github-pause-keeps-longer") is locked
