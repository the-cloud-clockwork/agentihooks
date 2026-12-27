"""Measures how long the lab's small grade write takes by the drive and the copies of its records."""

import json
import statistics
import subprocess
import sys
import threading
import time
import warnings
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_lab import lab_records, scheduler
from scripts.events import nats
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.inbox.records import Message, Records
from tests.chaos import slow_disk
from tests.events import nats_server

ROOT = Path(__file__).resolve().parents[2]
UNITS, WRITES, BESIDE = 300, 12, 2
FAST_S, FLUSH_S, SYNC_S = 0.003, 0.012, 0.045
WAIT_URL = nats_server._wait_url


def _program(counts: Path, tracer: int) -> int:
    named = slow_disk.pid_file(counts, tracer)
    stop = time.monotonic() + 10
    while time.monotonic() < stop:
        if named.exists() and (found := named.read_text()).endswith("\n"):
            return int(found)
        time.sleep(0.02)
    raise RuntimeError("the held server did not start")


async def _one_by_one(self: Records, messages: list[Message], name: str) -> int | None:
    seq = None
    for subject, data, headers in messages:
        answer = json.loads((await self._bus._nc.request(subject, data, timeout=10, headers=headers)).data)
        assert "error" not in answer, answer
        seq = answer["seq"]
    return seq


def _grade(run: str, turn: int) -> dict[str, Any]:
    units = {f"test:{n}": {"kind": "test", "key": str(n), "held": True, "verdict": ""} for n in range(UNITS)}
    units[f"test:{turn % UNITS}"]["verdict"] = str(turn)
    return {"run": run, "tier": 3, "conclusion": "", "units": units}


def _write(client: Any, run: str, turn: int) -> float:
    since = time.monotonic()
    client.transaction(partial(scheduler.stage_grade, document=_grade(run, turn)), scheduler.GRADES + run)
    return time.monotonic() - since


def _times(client: Any, first: int) -> list[float]:
    return [_write(client, "timed", first + n) for n in range(WRITES)]


def _said(times: list[float]) -> str:
    ms = [1000 * one for one in times]
    return f"mean {statistics.mean(ms):.0f} median {statistics.median(ms):.0f} max {max(ms):.0f} ms"


@pytest.mark.timeout(240)
@pytest.mark.parametrize(
    ("copies", "batched", "sync_s"),
    [
        pytest.param(1, True, FLUSH_S, id="one-copy-12ms"),
        pytest.param(1, True, SYNC_S, id="one-copy-45ms"),
        pytest.param(3, True, FLUSH_S, id="three-copies-12ms"),
        pytest.param(3, True, SYNC_S, id="three-copies-45ms"),
        pytest.param(1, False, FLUSH_S, id="no-batch-12ms"),
        pytest.param(1, False, SYNC_S, id="no-batch-45ms"),
        pytest.param(1, True, FAST_S, id="one-copy-fast-drive-3ms"),
    ],
)
def test_the_time_of_a_small_grade_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    copies: int,
    batched: bool,
    sync_s: float,
) -> None:
    counts, wrapper = tmp_path / "syncs", tmp_path / "bin" / "nats-server"
    counts.touch()
    wrapper.parent.mkdir()
    real = nats_server.binary()
    wrapper.write_text(
        f'#!/usr/bin/env bash\ncd "{ROOT}"\n'
        f'exec "{sys.executable}" -m tests.chaos.slow_disk {sync_s} "{counts}" "{real}" "$@"\n'
    )
    wrapper.chmod(0o755)

    def held_url(ports: Path, process: subprocess.Popen, deadline_s: float = 30, log: Path | None = None) -> str:
        return WAIT_URL(ports.with_name(f"nats-server_{_program(counts, process.pid)}.ports"), process, 30, log)

    monkeypatch.setattr(nats_server, "binary", lambda: str(wrapper))
    monkeypatch.setattr(nats_server, "_wait_url", held_url)
    sent: list[int] = []
    publish, others = (Records._publish, BESIDE) if batched else (_one_by_one, 0)

    async def counted(self: Records, messages: list[Message], name: str) -> int | None:
        sent.append(len(messages))
        return await publish(self, messages, name)

    monkeypatch.setattr(Records, "_publish", counted)
    with nats_server.cluster(tmp_path / "n") if copies == 3 else nats_server.running(tmp_path / "n") as found:
        url = found if isinstance(found, str) else found[0]
        hub = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
        lab_records.provision(cast(Bus, hub), copies)
        hub.close()
        settings = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}
        client = lab_records.opened(settings)
        _write(client, "timed", 0)
        before, sent[:] = counts.stat().st_size, []
        alone = _times(client, 1)
        syncs, records = (counts.stat().st_size - before) / WRITES, statistics.mean(sent)

        ended = threading.Event()

        def beside(run: str) -> None:
            mine, turn = lab_records.opened(settings), 0
            while not ended.is_set():
                _write(mine, run, turn)
                turn += 1

        threads = [threading.Thread(target=beside, args=(f"beside-{n}",)) for n in range(others)]
        for thread in threads:
            thread.start()
        try:
            time.sleep(1)
            busy = _times(client, WRITES + 1)
        finally:
            ended.set()
            for thread in threads:
                thread.join(60)
        kept = scheduler.stored_grade(client, scheduler.GRADES + "timed")
        assert json.loads(cast(dict[str, str], kept)["unit:test:24"])["verdict"] == "24"
    warnings.warn(
        f"FIGURE {request.node.callspec.id}: alone {_said(alone)}; beside {others} writers {_said(busy)}; "
        f"{records:.0f} records and {syncs:.1f} syncs a write",
        stacklevel=1,
    )
