import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import request_counts
from scripts.hive import headroom
from tests.events import nats_server
from tests.inbox import records_backend

READER = "scripts/hive/headroom.py:read"


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> Iterator[request_counts.RequestCounts]:
    found = request_counts.RequestCounts()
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
    request_counts.start("")
    client = object()
    request_counts.attach(client)
    request_counts.called()
    assert request_counts.CALLER.get() == request_counts.BACKGROUND


@pytest.mark.unit
@pytest.mark.feature("bus-request-counts")
def test_a_line_names_its_process_and_starts_the_next_interval(
    tmp_path: Path, counts: request_counts.RequestCounts
) -> None:
    counts.add(("few", "a"), requests=1)
    counts.add(("many", "b"), requests=2, received=10, errors=1)
    path = tmp_path / "counts.jsonl"
    ended = request_counts.write(counts, path, 5.0, 6.0)
    request_counts.write(counts, path, 5.0, ended)
    first, second = map(json.loads, path.read_text().splitlines())
    assert (first["started"], first["from"], first["to"]) == (5.0, 6.0, ended)
    assert first["rows"] == [
        {"caller": "many", "subject": "b", "requests": 2, "bytes": 10, "errors": 1},
        {"caller": "few", "subject": "a", "requests": 1, "bytes": 0, "errors": 0},
    ]
    assert (second["from"], second["rows"]) == (ended, [])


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
