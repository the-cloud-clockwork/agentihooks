from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.drills import work_sources
from scripts.feature_checks import snapshot_read_asked_again
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "snapshot-read-asked-again"


@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_passes_in_silence_and_fails_once_a_late_read_is_asked_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh_proof.CHECKS[CHECK] is snapshot_read_asked_again.told
    assert fresh_proof._observe(CHECK) is True
    assert tuple(capsys.readouterr()) == ("", "")

    async def once[T](step: str, operation: Callable[..., Awaitable[T]], *args: Any) -> T:
        return await operation(*args)

    monkeypatch.setattr(work_sources, "read_step", once)
    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_fails_once_a_late_read_is_asked_past_the_third_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert CHECK in fresh_proof.CHECKS

    async def patient[T](step: str, operation: Callable[..., Awaitable[T]], *args: Any) -> T:
        for _ in range(4):
            try:
                return await operation(*args)
            except BusTimeout:
                continue
        return await operation(*args)

    monkeypatch.setattr(work_sources, "read_step", patient)
    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_fails_once_any_failure_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CHECK in fresh_proof.CHECKS

    async def forgiving[T](step: str, operation: Callable[..., Awaitable[T]], *args: Any) -> T:
        for _ in range(2):
            try:
                return await operation(*args)
            except Exception:
                continue
        return await operation(*args)

    monkeypatch.setattr(work_sources, "read_step", forgiving)
    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_fails_once_a_plain_time_out_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CHECK in fresh_proof.CHECKS

    async def broad[T](step: str, operation: Callable[..., Awaitable[T]], *args: Any) -> T:
        for _ in range(2):
            try:
                return await operation(*args)
            except TimeoutError:
                continue
        return await operation(*args)

    monkeypatch.setattr(work_sources, "read_step", broad)
    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_fails_once_a_failure_comes_back_as_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CHECK in fresh_proof.CHECKS

    async def returning(step: str, operation: Callable[..., Awaitable[Any]], *args: Any) -> Any:
        for attempt in range(3):
            try:
                return await operation(*args)
            except BusTimeout as late:
                if attempt == 2:
                    return late
            except Exception as failure:
                return failure

    monkeypatch.setattr(work_sources, "read_step", returning)
    assert fresh_proof._observe(CHECK) is False
