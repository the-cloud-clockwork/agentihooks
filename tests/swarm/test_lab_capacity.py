"""The swarm reads the CI lab capacity into its lab block, its status and the lab_capacity metrics table."""

import json
import threading
from typing import Any

import pytest

from scripts.ci_lab import contract
from scripts.ci_lab import metrics as lab_metrics
from scripts.ci_lab.capacity import Load, document
from scripts.swarm import cli, lab_capacity, status
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.joined_server import joined
from tests.swarm.test_cli import env as env

NOW = 1_800_000_000_000
LOAD = Load(
    pending={"queue": (30.0, 30.0)},
    running={"queue": 1},
    slots_total=4,
    slots_busy=1,
)
DOC = {
    "classes": {
        "queue": {"pending": 2, "running": 1, "predicted_wait_s": 20.0},
        "hotfix": {"pending": 1, "running": 0, "predicted_wait_s": None},
    },
    "slots": {"total": 4, "busy": 4, "free": 0},
    "utilisation": 1.0,
}


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch) -> Any:
    server = joined(lab_metrics.serve("127.0.0.1", 0, lambda: LOAD, lab_metrics.Registry()))
    monkeypatch.setattr(contract, "METRICS_PORT", server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{contract.SCHEDULER_PORT}"
    server.shutdown()
    server.server_close()


class Reply:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


@pytest.mark.feature("lab-capacity-reader")
def test_read_returns_the_capacity_document_the_lab_serves(lab: str) -> None:
    doc = lab_capacity.read(lab)
    assert doc["classes"]["queue"] == {
        "pending": 2,
        "running": 1,
        "predicted_wait_s": 20.0,
        "verdict_cache_hit_ratio": None,
    }
    assert (doc["slots"], doc["utilisation"]) == ({"total": 4, "busy": 1, "free": 3}, 0.25)
    assert "budget_fraction" not in doc
    assert "shed" not in doc


@pytest.mark.feature("lab-capacity-reader")
def test_read_asks_the_metrics_port_of_the_lab_host_within_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, float]] = []

    def answer(url: str, timeout: float) -> Reply:
        asked.append((url, timeout))
        return Reply(json.dumps(DOC).encode())

    monkeypatch.setattr(lab_capacity, "urlopen", answer)
    assert lab_capacity.read("http://lab:8800/") == DOC
    assert lab_capacity.read("http://lab-X") == DOC
    assert lab_capacity.read("http://lab:/") == DOC
    assert lab_capacity.read("http://[::1]:8800/lab") == DOC
    assert asked == [
        ("http://lab:9108/capacity", 3),
        ("http://lab-X:9108/capacity", 3),
        ("http://lab:9108/capacity", 3),
        ("http://[::1]:9108/capacity", 3),
    ]


@pytest.mark.parametrize("body", [b"[]", b'{"slots": {}}', b'{"classes": []}'], ids=["list", "missing", "not-a-map"])
def test_read_refuses_a_document_without_classes(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(body))
    with pytest.raises(ValueError) as refused:
        lab_capacity.read("http://lab:8800")
    assert str(refused.value) == "lab capacity document carries no classes"


@pytest.mark.feature("lab-capacity-reader")
def test_rows_carry_one_checked_row_per_class() -> None:
    found = lab_capacity.rows("sw", DOC, NOW)
    path = {"plan": "", "phase": "", "slice": "", "task": ""}
    shared = {"ledger": "sw", "ts_ms": NOW, **path, "slots_total": 4, "slots_busy": 4}
    assert found == [
        {
            "event_id": f"lab-capacity:sw:{NOW}:hotfix",
            **shared,
            "class": "hotfix",
            "pending": 1,
            "running": 0,
            "predicted_wait_s": -1.0,
            "utilisation": 1.0,
        },
        {
            "event_id": f"lab-capacity:sw:{NOW}:queue",
            **shared,
            "class": "queue",
            "pending": 2,
            "running": 1,
            "predicted_wait_s": 20.0,
            "utilisation": 1.0,
        },
    ]
    for row in found:
        lab_capacity.TABLE.check(row)
    assert lab_capacity.TABLE.name == "lab_capacity"


def test_status_is_none_before_any_read(store: RedisStore) -> None:
    assert lab_capacity.status(store, "sw") is None


def test_a_config_stored_before_the_lab_url_field_reads_no_lab(store: RedisStore) -> None:
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.redis.hdel(store.key("sw", "config"), "lab_url")
    assert store.config("sw").lab_url == ""


def test_capture_without_a_lab_url_reads_nothing(store: RedisStore) -> None:
    assert lab_capacity.capture(store, "sw", "", NOW) == []
    assert store.redis.exists(store.key("sw", "lab-capacity")) == 0


@pytest.mark.feature("lab-capacity-reader")
def test_capture_keeps_the_capacity_in_the_lab_block_and_returns_its_rows(store: RedisStore, lab: str) -> None:
    found = lab_capacity.capture(store, "sw", lab, NOW)
    assert [row["class"] for row in found] == sorted(lab_capacity.read(lab)["classes"])
    block = json.loads(store.redis.get(store.key("sw", "lab-capacity")))
    assert block == {"url": lab, "at": NOW, "capacity": lab_capacity.read(lab), "error": "", "error_at": 0}


@pytest.mark.feature("lab-full-pool-wait")
def test_a_full_lab_reading_carries_the_pull_request_wait_the_claim_hold_reads(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    full = Load({"pull_request": (1800.0, 1200.0)}, {"queue": 2}, slots_total=2, slots_busy=2, frees_in=(900.0, 600.0))
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(json.dumps(document(full)).encode()))
    found = lab_capacity.capture(store, "sw", "http://lab:8800", NOW)
    block = lab_capacity.status(store, "sw")
    assert block is not None
    assert block["capacity"]["slots"]["free"] == 0
    assert block["capacity"]["classes"]["pull_request"]["predicted_wait_s"] == 2250.0
    assert {row["class"]: row["predicted_wait_s"] for row in found}["pull_request"] == 2250.0


def test_a_failed_capture_keeps_the_last_capacity_and_records_the_error(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(json.dumps(DOC).encode()))
    lab_capacity.capture(store, "sw", "http://lab:8800", NOW)
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(b"[]"))
    assert lab_capacity.capture(store, "sw", "http://lab:8800", NOW + 60_000) == []
    assert lab_capacity.status(store, "sw") == {
        "url": "http://lab:8800",
        "at": NOW,
        "capacity": DOC,
        "error": "lab capacity document carries no classes",
        "error_at": NOW + 60_000,
    }


def test_a_first_failed_capture_records_only_the_error(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(url: str, timeout: float) -> Reply:
        raise OSError("connection refused")

    monkeypatch.setattr(lab_capacity, "urlopen", refuse)
    assert lab_capacity.capture(store, "sw", "http://lab:8800", NOW) == []
    assert lab_capacity.status(store, "sw") == {
        "url": "http://lab:8800",
        "error": "connection refused",
        "error_at": NOW,
    }


def test_a_failed_capture_of_a_new_lab_drops_the_old_labs_capacity(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(json.dumps(DOC).encode()))
    lab_capacity.capture(store, "sw", "http://old-lab:8800", NOW)
    monkeypatch.setattr(lab_capacity, "urlopen", lambda url, timeout: Reply(b"[]"))
    assert lab_capacity.capture(store, "sw", "http://new-lab:8800", NOW + 60_000) == []
    assert lab_capacity.status(store, "sw") == {
        "url": "http://new-lab:8800",
        "error": "lab capacity document carries no classes",
        "error_at": NOW + 60_000,
    }


def test_status_json_carries_the_lab_block_of_the_configured_lab(env: Any, lab: str) -> None:
    store, _, _ = env
    cli.main(["sw", "create", "--repo", "/repo"])
    assert status.status_report(store, "sw", {"tasks": []})["lab"] is None
    cli.main(["sw", "set", f"lab-url={lab}"])
    assert store.config("sw").lab_url == lab
    lab_capacity.capture(store, "sw", store.config("sw").lab_url, NOW)
    report = status.status_report(store, "sw", {"tasks": []})
    assert report["lab"]["capacity"]["slots"] == {"total": 4, "busy": 1, "free": 3}
    assert report["config"]["lab_url"] == lab


def test_set_lab_url_refuses_an_address_that_is_not_http(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["sw", "create", "--repo", "/repo"])
    capsys.readouterr()
    assert cli.main(["sw", "set", "lab-url=ftp://lab"]) == 1
    assert (
        capsys.readouterr().err.strip()
        == "swarm: lab-url takes an http or https address with a host and no credentials"
    )
    assert env[0].config("sw").lab_url == ""
