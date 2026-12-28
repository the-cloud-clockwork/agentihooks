"""A flush nobody waits for: at most one waits in the queue, and a process whose worker is gone exits at once."""

import queue
import threading

import pytest

from hooks.observability import otel

pytestmark = pytest.mark.unit


class Provider:
    def __init__(self) -> None:
        self.flushes = 0

    def force_flush(self, timeout: int) -> bool:
        self.flushes += 1
        return True


@pytest.fixture
def waiting(monkeypatch: pytest.MonkeyPatch) -> "queue.Queue[tuple[object, ...]]":
    """The queue of a worker stuck in an export, which takes nothing."""
    stuck: queue.Queue[tuple[object, ...]] = queue.Queue(maxsize=2)
    monkeypatch.setattr(otel, "_q", stuck)
    monkeypatch.setattr(otel, "_flush_waits", threading.Event())
    return stuck


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_one_flush_waits_behind_a_stuck_export_and_the_next_waits_once_it_ran(
    waiting: "queue.Queue[tuple[object, ...]]", monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = Provider()
    monkeypatch.setattr(otel, "_providers", [provider])
    otel.flush_soon()
    otel.flush_soon()
    assert waiting.qsize() == 1
    otel._dispatch_op(waiting.get_nowait())
    assert provider.flushes == 1
    otel.flush_soon()
    assert waiting.qsize() == 1


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_a_full_queue_drops_the_flush_and_a_later_one_still_waits(
    waiting: "queue.Queue[tuple[object, ...]]",
) -> None:
    waiting.put_nowait(("gauge",))
    waiting.put_nowait(("gauge",))
    otel.flush_soon()
    waiting.get_nowait()
    otel.flush_soon()
    assert [waiting.get_nowait()[0] for _ in range(2)] == ["gauge", "flush"]


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_a_process_that_sent_nothing_queues_no_flush(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otel, "_q", None)
    otel.flush_soon()
    assert otel._q is None


@pytest.mark.feature("swarm-controller-pass-telemetry")
@pytest.mark.parametrize("alive", [True, False])
def test_the_exit_flushes_only_while_the_worker_lives(monkeypatch: pytest.MonkeyPatch, alive: bool) -> None:
    ended = threading.Thread(target=int)
    ended.start()
    ended.join()
    flushed: list[bool] = []
    monkeypatch.setattr(otel, "_worker", threading.current_thread() if alive else ended)
    monkeypatch.setattr(otel, "_flush_pending", lambda: flushed.append(True) or True)
    otel._flush_at_exit()
    assert flushed == [True] * alive
