"""A lab unit survives a scheduler roll: its worker retries an unanswered delivery call while the lease heartbeats."""

import email.message
import http.client
import threading
import time
import urllib.error
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts.ci_lab import lease_api, queue, worker, worktrees
from tests.ci_lab.test_worker import (
    UNIT_A,
    Calls,
    Counted,
    Garbled,
    Signer,
    Sink,
    beating,
    clock,
    finished,
    found,
    jobs,
    lab,
    scheduler,
    sink,
)
from tests.joined_server import joined

__all__ = ["clock", "jobs", "lab", "scheduler", "sink"]

REFUSED = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
CLOSED = http.client.RemoteDisconnected("Remote end closed connection without response")
UNAVAILABLE = urllib.error.HTTPError("http://lab", 503, "Service Unavailable", email.message.Message(), None)
MISSING = urllib.error.HTTPError("http://lab", 404, "Not Found", email.message.Message(), None)
DELIVERED = {"/h1:test:a/report": b'{"key": "a"}', "/h1:test:a/log": b"log of h1"}


@dataclass(frozen=True)
class Rolling(Calls):
    """A client whose named call goes unanswered the given number of times."""

    call: str = ""
    error: Exception = REFUSED
    times: int = 1
    failed: list[str] = field(default_factory=list[str])

    def _roll(self, call: str) -> None:
        if call == self.call and len(self.failed) < self.times:
            self.failed.append(call)
            raise self.error

    def upload_url(self, job: str, token: str, name: str) -> str | None:
        self._roll("upload_url")
        return super().upload_url(job, token, name)

    def put(self, url: str, path: Path) -> None:
        self._roll("put")
        super().put(url, path)

    def complete(self, job: str, token: str, outcome: str) -> bool:
        self._roll("complete")
        return super().complete(job, token, outcome)


class Pause(threading.Event):
    """An abandoned event that records each backoff and waits only until the lab hears one more heartbeat."""

    def __init__(self, lab: Counted) -> None:
        super().__init__()
        self.lab = lab
        self.waits: list[float | None] = []
        self.beaten: list[bool] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        self.beaten.append(beating(self.lab, len(self.lab.beats) + 1))
        return self.is_set()


class Brief(threading.Event):
    """An abandoned event whose backoffs last 20 milliseconds."""

    def wait(self, timeout: float | None = None) -> bool:
        time.sleep(0.02)
        return self.is_set()


def rolled(
    client: worker.Client, run: worker.Executor, tmp_path: Path, abandoned: threading.Event, grace_s: float = 30.0
) -> worker.Worker:
    return worker.Worker(
        client,
        {"test": run},
        "pod-1",
        1,
        tmp_path,
        wait_ms=0,
        heartbeat_s=0.01,
        grace_s=grace_s,
        abandoned=abandoned,
        memory_bytes=100 * 1024**3,
    )


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
@pytest.mark.parametrize(
    "failure",
    [(call, error) for call in ("upload_url", "put", "complete") for error in (REFUSED, CLOSED, UNAVAILABLE)],
    ids=lambda failure: f"{failure[0]}-{type(failure[1]).__name__}",
)
def test_an_unanswered_delivery_call_is_retried_while_the_lease_heartbeats(
    scheduler: str,
    lab: Counted,
    jobs: queue.Queue,
    sink: Sink,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failure: tuple[str, Exception],
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    call, error = failure
    pause = Pause(lab)
    client = Rolling(scheduler, call=call, error=error, times=3)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, pause)
    pod.run_once()

    assert pod.drain() == []
    assert found(jobs, "h1:test:a").outcome == "passed"
    assert sink.bodies == DELIVERED
    assert client.failed == [call] * 3
    assert pause.waits == [1.0, 2.0, 4.0]
    assert pause.beaten == [True, True, True]
    assert "crashed" not in capsys.readouterr().err


@dataclass
class Port:
    """The lease API on one port that a scheduler roll closes and opens again."""

    lab: Counted
    sink: Sink
    number: int = 0
    server: ThreadingHTTPServer | None = None

    def open(self) -> None:
        self.server = joined(lease_api.serve("127.0.0.1", self.number, self.lab, Signer(self.sink.url)))
        self.number = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


class Rolled(threading.Event):
    """An abandoned event whose second backoff ends with the scheduler's port open again."""

    def __init__(self, port: Port) -> None:
        super().__init__()
        self.port = port
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        if len(self.waits) == 2:
            self.port.open()
        return self.is_set()


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
@pytest.mark.parametrize("call", ["upload_url", "complete"])
def test_a_unit_is_delivered_though_the_scheduler_s_port_closes_during_its_delivery(
    lab: Counted, jobs: queue.Queue, sink: Sink, tmp_path: Path, capsys: pytest.CaptureFixture[str], call: str
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    port = Port(lab, sink)
    port.open()
    closed: list[str] = []

    @dataclass(frozen=True)
    class Closing(worker.Client):
        def _close(self, name: str) -> None:
            if name == call and not closed:
                closed.append(name)
                port.close()

        def upload_url(self, job: str, token: str, name: str) -> str | None:
            self._close("upload_url")
            return super().upload_url(job, token, name)

        def complete(self, job: str, token: str, outcome: str) -> bool:
            self._close("complete")
            return super().complete(job, token, outcome)

    roll = Rolled(port)
    client = Closing(f"http://127.0.0.1:{port.number}")
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, roll)
    try:
        pod.run_once()

        assert pod.drain() == []
    finally:
        port.close()
    printed = capsys.readouterr().err
    assert "crashed" not in printed
    assert "delivery call failed, retrying in 1s: URLError(ConnectionRefusedError(111" in printed
    assert roll.waits == [1.0, 2.0]
    assert found(jobs, "h1:test:a").outcome == "passed"
    assert sink.bodies == DELIVERED


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_an_unanswered_completion_of_an_unserved_unit_is_retried(
    scheduler: str, lab: Counted, jobs: queue.Queue, tmp_path: Path
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})

    def gone(_lease: worker.Lease, _root: Path) -> worker.Finished:
        raise worktrees.Unserved(128, ["git", "fetch"])

    pod = rolled(Rolling(scheduler, call="complete"), gone, tmp_path, Pause(lab))
    pod.run_once()

    assert pod.drain() == []
    assert found(jobs, "h1:test:a").outcome == "unserved"


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_a_lease_lost_while_its_delivery_waits_ends_the_delivery_with_no_upload_and_no_crash(
    scheduler: str, jobs: queue.Queue, sink: Sink, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})

    @dataclass(frozen=True)
    class Taken(Rolling):
        def upload_url(self, job: str, token: str, name: str) -> str | None:
            jobs.finish(found(jobs, job), token, "taken")
            return super().upload_url(job, token, name)

    client = Taken(scheduler, call="upload_url", times=1_000_000)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief())
    pod.run_once()

    assert pod.drain() == []
    assert found(jobs, "h1:test:a").outcome == "taken"
    assert sink.bodies == {}
    assert "crashed" not in capsys.readouterr().err


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_a_delivery_still_unanswered_when_the_termination_grace_ends_is_abandoned(
    scheduler: str, jobs: queue.Queue, sink: Sink, tmp_path: Path
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    client = Rolling(scheduler, call="upload_url", times=1_000_000)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief(), grace_s=0.3)
    pod.run_once()
    (future,) = pod.running
    pod.stop()

    assert [lease.job for lease in pod.run()] == ["h1:test:a"]
    assert future.exception(timeout=10) is None
    assert len(client.failed) > 1
    assert sink.bodies == {}


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_a_delivery_unanswered_past_its_window_crashes_the_unit_and_leaves_it_to_reap(
    scheduler: str,
    jobs: queue.Queue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(worker, "DELIVERY_SECONDS", worker.TIMEOUT_SECONDS + 3)
    jobs.enqueue([UNIT_A], "h1", {})
    client = Rolling(scheduler, call="upload_url", times=1_000_000)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief())
    pod.run_once()

    assert pod.drain() == []
    assert client.failed == ["upload_url"] * 3
    assert found(jobs, "h1:test:a").state == "leased"
    assert "unit h1:test:a crashed: URLError(ConnectionRefusedError(111" in capsys.readouterr().err


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_a_delivery_call_answered_with_a_client_error_crashes_the_unit_at_once(
    scheduler: str, jobs: queue.Queue, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    client = Rolling(scheduler, call="upload_url", error=MISSING, times=1_000_000)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief())
    pod.run_once()

    assert pod.drain() == []
    assert client.failed == ["upload_url"]
    assert found(jobs, "h1:test:a").state == "leased"
    assert "unit h1:test:a crashed: <HTTPError 404" in capsys.readouterr().err


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_a_completion_the_scheduler_applied_before_its_reply_was_lost_ends_with_no_crash(
    scheduler: str, jobs: queue.Queue, sink: Sink, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})

    @dataclass(frozen=True)
    class Cut(Rolling):
        def complete(self, job: str, token: str, outcome: str) -> bool:
            applied = super().complete(job, token, outcome)
            if applied:
                self.failed.append("complete")
                raise CLOSED
            return applied

    client = Cut(scheduler)
    pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief())
    pod.run_once()

    assert pod.drain() == []
    assert client.failed == ["complete"]
    assert found(jobs, "h1:test:a").outcome == "passed"
    assert sink.bodies == DELIVERED
    assert "crashed" not in capsys.readouterr().err


@contextmanager
def garbling(scheduler: str, route: str, answer: bytes, times: int) -> Iterator[Garbled]:
    """The scheduler behind a server that gives the route's first calls the answer instead."""
    garbled = Garbled(scheduler, answer, route, times)
    threading.Thread(target=garbled.server.serve_forever, daemon=True).start()
    try:
        yield garbled
    finally:
        garbled.server.shutdown()
        garbled.server.server_close()


NO_OBJECT = [b"", b"no json", b"\xff", b"null", b"[]"]
NO_URL = [b"{}", b'{"url": null}', b'{"url": ""}', b'{"url": "no address"}']


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
@pytest.mark.parametrize(
    "malformed",
    [
        *((route, answer, "is no JSON object") for route in ("/upload-url", "/complete") for answer in NO_OBJECT),
        *(("/upload-url", answer, "holds no url") for answer in NO_URL),
    ],
)
def test_a_malformed_answer_to_a_delivery_call_is_tried_again_and_the_unit_delivered(
    scheduler: str,
    lab: Counted,
    jobs: queue.Queue,
    sink: Sink,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    malformed: tuple[str, bytes, str],
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    route, answer, named = malformed
    pause = Pause(lab)
    with garbling(scheduler, route, answer, times=2) as garbled:
        client = worker.Client(garbled.url)
        pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, pause)
        pod.run_once()

        assert pod.drain() == []
    assert garbled.answers == []
    assert found(jobs, "h1:test:a").outcome == "passed"
    assert sink.bodies == DELIVERED
    assert pause.waits == [1.0, 2.0]
    told = [line for line in capsys.readouterr().err.splitlines() if line.startswith("ci-lab worker:")]
    assert told == [
        f"ci-lab worker: delivery call failed, retrying in {delay}s: Malformed('the answer to {route} {named}')"
        for delay in (1, 2)
    ]


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
@pytest.mark.parametrize("route", ["/upload-url", "/complete"])
def test_a_delivery_answered_malformed_past_its_window_crashes_the_unit_by_name_without_its_token(
    scheduler: str,
    jobs: queue.Queue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    route: str,
) -> None:
    monkeypatch.setattr(worker, "DELIVERY_SECONDS", worker.TIMEOUT_SECONDS + 3)
    jobs.enqueue([UNIT_A], "h1", {})
    with garbling(scheduler, route, b"null", times=1_000) as garbled:
        client = worker.Client(garbled.url)
        pod = rolled(client, lambda lease, _root: finished(tmp_path, lease), tmp_path, Brief())
        pod.run_once()

        assert pod.drain() == []
    left = found(jobs, "h1:test:a")
    printed = capsys.readouterr().err
    assert len(garbled.answers) < 1_000 - 1
    assert left.state == "leased"
    assert f"unit h1:test:a crashed: Malformed('the answer to {route} is no JSON object')" in printed
    assert left.token
    assert left.token not in printed
