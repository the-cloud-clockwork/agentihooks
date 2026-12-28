from collections.abc import Iterator
from threading import Lock
from typing import Any

import pytest

from scripts.ci_lab import queue, stored_kinds, turn_times
from tests.ci_lab.test_queue import found, unit
from tests.ci_lab.test_turn_times import Seconds, printed, seconds
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

__all__ = ["seconds"]

HEAD = "$KV.ci-lab-records.k.agentihooks-ci."
PART = "$KV.ci-lab-records.p.agentihooks-ci."


@pytest.fixture
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with running(tmp_path_factory.mktemp("lab-stored") / "nats") as url, opened(url, "lab-stored") as records:
        yield records


@pytest.mark.feature("lab-queue-turn-line")
@pytest.mark.parametrize(
    ("subject", "kind"),
    [
        (f"{HEAD}queue.job.4f1c:test:a1", "queue job"),
        (f"{HEAD}queue.leased", "queue leased"),
        (f"{HEAD}queue.head.4f1c.pending", "queue head"),
        (f"{PART}queue.pending.9b2e.17", "queue pending part"),
        (f"{HEAD}grade.4f1c", "grade"),
        (f"{PART}waiting.9b2e.17", "waiting part"),
        ("$KV.ci-lab-records._check.3", "check"),
        ("$KV.ci-lab-records._gate", "other"),
        ("$KV.ci-lab-records.k.agentihooks-ci", "other"),
        (f"{HEAD}queue", "queue"),
        ("short", "other"),
    ],
)
def test_a_kind_names_what_a_record_holds_and_never_a_commit_or_a_job(subject: str, kind: str) -> None:
    assert stored_kinds.kind(subject) == kind


@pytest.mark.feature("lab-queue-turn-line")
def test_the_line_names_the_stored_messages_by_kind_once(capsys: pytest.CaptureFixture[str], seconds: Seconds) -> None:
    stored = stored_kinds.STORED
    stored.add([f"{HEAD}queue.job.a", "$KV.ci-lab-records._check.0", "$KV.ci-lab-records._check.1"])
    stored.add([f"{HEAD}queue.leased", "$KV.ci-lab-records._check.0"])
    stored.add([f"{HEAD}queue.offers"])
    holds = turn_times.Holds(read=lambda: None)
    lines: list[str] = []
    for _ in range(2):
        with holds.taken(Lock(), "claim"):
            seconds.now += turn_times.EVERY_S
        lines.append(printed(capsys))
    assert (
        "stored 6 messages in 3 steps, 2 of them batches: 3 check, 1 queue job, 1 queue leased, 1 queue offers; a hand over"
        in lines[0]
    )
    assert "claim 60.0 s in 1; a hand over" in lines[1]


@pytest.mark.feature("lab-queue-turn-line")
def test_a_claim_and_a_refused_step_are_counted_as_the_server_stored_them(client: Any) -> None:
    jobs, stored = queue.Queue(client), stored_kinds.Stored()
    names = jobs.enqueue([unit(f"u{number}") for number in range(4)], "head", {})
    client.store.records.on_stored = stored.add
    first = client.store.records._run(client.store.records._info())["state"]["last_seq"]
    for name in names:
        assert jobs.claim(found(jobs, name), "w", f"token-{name}", 100, 50)
    assert not jobs.claim(found(jobs, names[0]), "w", "late", 100, 50)
    last = client.store.records._run(client.store.records._info())["state"]["last_seq"]
    kinds, steps, batches = stored.take()
    assert sum(kinds.values()) == last - first
    assert (steps, batches, kinds["queue job"]) == (4, 4, 4)
    assert stored.take() == ({}, 0, 0)
