from collections import Counter
from pathlib import Path

import pytest

from scripts.hive import scope
from scripts.inbox.record_client import StoreClient
from scripts.tick.steps import host
from tests.inbox.test_record_client import Moving
from tests.swarm import test_long_wait as cases


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_native_first_logging_pass_batches_fifty_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cases.gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(cases.waits.time, "time", lambda: cases.NOW / 1000)
    monkeypatch.setattr(cases.records, "boot_s", lambda: cases.NOW / 1000)
    measured: dict[int, Counter[str]] = {}
    for count in (2, 50):
        native = Moving()
        client = StoreClient(lambda: native)
        assert client.on_records()
        monkeypatch.setattr(cases, "StoreDouble", lambda: client)
        rig = cases.Rig("observe")
        rig.crew(count)
        agents = host.listed(rig.store, "sw")
        with scope.one_pass():
            scope.joined(client)
            native.reads.clear()
            commits = native.commits
            actions = rig.step(agents, cases.NOW + 20 * cases.MINUTE)
            measured[count] = Counter(keyed_reads=len(native.reads), commits=native.commits - commits)
            print(f"native waits={count} requests={dict(measured[count])} keys_per_read={list(map(len, native.reads))}")
        expected = {f"engineer@a1b2c3-1{number:03}" for number in range(1, count, 2)}
        lines = cases.long_wait.quiet.kept_lines(rig.store, "sw", cases.long_wait.LOGGED, cases.NOW)
        assert {line["agent"] for line in lines} == expected
        assert len(actions) == len(expected)
        assert rig.run(cases.NOW + 21 * cases.MINUTE) == []
    assert measured[50] == measured[2], dict(measured)
    assert measured[50]["keyed_reads"] <= cases.MOST_REQUESTS, dict(measured)
