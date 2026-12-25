import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import request_counts
from scripts.hive import headroom
from scripts.init_agent import _swarm_exports
from tests.events import nats_server
from tests.inbox import records_backend

READER = "scripts/hive/headroom.py:read"


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> Iterator[request_counts.RequestCounts]:
    found = request_counts.RequestCounts(Path(os.devnull))
    monkeypatch.setattr(request_counts, "_counts", found)
    yield found


def of_reader(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["caller"].startswith(READER) and row["subject"].endswith(".headroom")]


@pytest.mark.integration
@pytest.mark.feature("bus-request-counts")
def test_a_read_of_a_missing_record_counts_as_an_error_of_the_function_that_asked(
    tmp_path: Path, counts: request_counts.RequestCounts
) -> None:
    with nats_server.running(tmp_path / "jetstream") as url, records_backend.opened(url, "counted") as client:
        counts.take()
        for _ in range(3):
            assert headroom.read(client, "none", 0) is None
        [missing] = of_reader(counts.take())
        assert (missing["requests"], missing["errors"]) == (3, 3)
        assert missing["subject"].startswith("STREAM.MSG.GET.KV_counted $KV.counted.")
        client.set(headroom.key("some"), json.dumps({"measured_at": 0, "pad": "x" * 1000}))
        counts.take()
        assert headroom.read(client, "some", 0) is not None
        [held] = of_reader(counts.take())
        assert (held["requests"], held["errors"]) == (1, 0)
        assert held["bytes"] > 1000


@pytest.mark.integration
@pytest.mark.feature("bus-request-counts")
def test_the_messages_that_answer_a_read_of_several_keys_count_for_its_request(
    tmp_path: Path, counts: request_counts.RequestCounts
) -> None:
    with nats_server.running(tmp_path / "jetstream") as url, records_backend.opened(url, "counted") as client:
        client.set("a", "x" * 1000)
        client.set("b", "y" * 1000)
        counts.take()
        assert client.mget(["a", "b"]) == ["x" * 1000, "y" * 1000]
        [direct] = [row for row in counts.take() if row["subject"].startswith("DIRECT.GET.")]
        assert (direct["requests"], direct["errors"]) == (1, 0)
        assert direct["bytes"] > 2000


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_a_connection_is_left_alone_unless_the_counts_were_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(request_counts, "_counts", None)
    monkeypatch.delenv(request_counts.COUNTS_ENV, raising=False)
    request_counts.start()
    client = object()
    before = request_counts.CALLER.set("asked before")
    try:
        request_counts.attach(client)
        request_counts.called()
        assert request_counts.CALLER.get() == "asked before"
    finally:
        request_counts.CALLER.reset(before)


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_a_line_names_its_program_and_starts_the_next_interval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "counts.jsonl"
    monkeypatch.setattr(sys, "argv", ["/opt/bin/agentihooks", "msg", "privateword", "a private text"])
    counts = request_counts.RequestCounts(path)
    counts.add(("few", "a"), requests=1)
    counts.add(("many", "b"), requests=2, received=10, errors=1)
    counts.write()
    counts.add(("few", "a"), requests=1)
    counts.write()
    first, second = lines(path)
    assert (first["program"], first["pid"]) == ("agentihooks msg", os.getpid())
    assert first["rows"] == [
        {"caller": "many", "subject": "b", "requests": 2, "bytes": 10, "errors": 1},
        {"caller": "few", "subject": "a", "requests": 1, "bytes": 0, "errors": 0},
    ]
    assert first["started"] == first["from"] == second["started"]
    assert second["from"] == first["to"]


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_nothing_is_written_for_an_interval_without_a_request(tmp_path: Path) -> None:
    path = tmp_path / "counts.jsonl"
    request_counts.RequestCounts(path).write()
    assert not path.exists()


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_a_call_writes_the_counts_once_the_interval_is_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "counts.jsonl"
    counts = request_counts.RequestCounts(path)
    monkeypatch.setattr(request_counts, "_counts", counts)
    counts.add(("one", "a"), requests=1)
    request_counts.called()
    assert not path.exists()
    counts.since -= request_counts.EVERY_S
    request_counts.called()
    assert [row["caller"] for row in lines(path)[0]["rows"]] == ["one"]


SHORT = """
import os, sys
from scripts.events import request_counts
request_counts.start()
request_counts._counts.add(("short", "a"), requests=1)
{fork}
{end}
"""
FORKED = """
if os.fork() == 0:
    request_counts.flush()
    os._exit(0)
os.wait()
"""


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
@pytest.mark.parametrize("fork", ["", FORKED])
@pytest.mark.parametrize("end", ["sys.exit(0)", "from hooks._async import leave; leave(0)"])
def test_a_program_that_ends_at_once_writes_its_counts_and_no_child_writes_them_again(
    tmp_path: Path, end: str, fork: str
) -> None:
    path = tmp_path / "counts.jsonl"
    environ = {**os.environ, request_counts.COUNTS_ENV: str(path), "PYTHONPATH": str(request_counts.ROOT)}
    subprocess.run([sys.executable, "-c", SHORT.format(end=end, fork=fork)], env=environ, check=True, timeout=60)
    [line] = lines(path)
    assert [row["caller"] for row in line["rows"]] == ["short"]


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_a_blocking_hook_keeps_its_exit_code_when_its_counts_cannot_be_written(tmp_path: Path) -> None:
    unwritable = {**os.environ, request_counts.COUNTS_ENV: str(tmp_path), "PYTHONPATH": str(request_counts.ROOT)}
    script = SHORT.format(fork="os.close(2)", end="from hooks._async import leave; leave(2)")
    ended = subprocess.run([sys.executable, "-c", script], env=unwritable, timeout=60)
    assert ended.returncode == 2


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_an_agent_counts_into_the_file_of_the_hive_that_starts_it() -> None:
    name = request_counts.COUNTS_ENV
    assert f"export {name}=/tmp/counts\n" in _swarm_exports({"AGENTIHOOKS_SWARM": "some", name: "/tmp/counts"})
    assert name not in _swarm_exports({"AGENTIHOOKS_SWARM": "some"})


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        ("$JS.API.STREAM.MSG.GET.KV_b", {"last_by_subj": "$KV.b.h.agent-12.x"}, "STREAM.MSG.GET.KV_b $KV.b.h.#.x"),
        ("rig.JS.STREAM.INFO.KV_b", None, "STREAM.INFO.KV_b"),
        ("$JS.API.CONSUMER.CREATE.S", {"config": {"filter_subjects": ["a.b"]}}, "CONSUMER.CREATE.S a.b"),
        ("slots.rig.root", {"any": 1}, "slots.rig.root"),
        ("$JS.API.STREAM.MSG.GET.S", {"last_by_subj": 7}, "STREAM.MSG.GET.S"),
        ("$JS.API.CONSUMER.CREATE.S", {"multi_last": 5}, "CONSUMER.CREATE.S"),
        ("$JS.API.STREAM.INFO.S", [1], "STREAM.INFO.S"),
    ],
)
def test_a_request_is_named_by_its_call_and_its_first_subject(subject: str, body: Any, expected: str) -> None:
    assert request_counts.about(subject, json.dumps(body).encode() if body else b"") == expected
