import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from scripts.feature_checks import snapshots_time_index
from scripts.swarm import fresh_proof, metrics_ledger

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "clickhouse/clickhouse-server:24.1-alpine"
FIRST_MS = 1_790_000_000_000
READING_MS = 5 * 60 * 1000
DAY_READINGS = 288
DAYS = 30
ITEMS = 30
LEDGERS = ("alpha", "beta", "gamma")
pytestmark = [pytest.mark.xdist_group("metrics-rows-read"), pytest.mark.timeout(func_only=True)]
SEED = """
INSERT INTO swarm.ledger_snapshots (event_id, ledger, ts_ms, measure, state, item, value)
SELECT concat('snapshot:', '{ledger}', ':', toString(at), ':', hex(sipHash64(item_number))), '{ledger}',
       {first} + intDiv(number, {items}) * {step} AS at, 'tasks', if(item_number % 2 = 0, 'open', 'done'),
       toString(number % {items} AS item_number), toFloat64(number % 97)
FROM numbers({start}, {count})
"""
SLOW_DOCKER = """#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == run ]]; then sleep 7; fi
if [[ "$1 $2" == "exec -i" ]]; then
  sql="$(cat)"
  case "$sql" in
    *"use_skip_indexes = 0"*) cat "$ANSWERS/answer-0.json" ;;
    *"use_skip_indexes = 1"*) cat "$ANSWERS/answer-1.json" ;;
  esac
fi
"""
DAY_PANEL = """
SELECT ledger, ts_ms, count() AS readings, sumIf(value, state = 'open') AS open FROM swarm.ledger_snapshots
PREWHERE ts >= fromUnixTimestamp64Milli(toInt64({since})) AND ts < fromUnixTimestamp64Milli(toInt64({until}))
    AND ledger IN ('alpha')
GROUP BY ledger, ts_ms ORDER BY ts_ms SETTINGS use_skip_indexes = {indexed} FORMAT JSON
"""


def client(container: str, sql: str) -> str:
    done = subprocess.run(
        ["docker", "exec", "-i", container, "clickhouse-client", "--multiquery"],
        input=sql,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def seed(container: str, ledger: str, start_day: int, days: int) -> None:
    day_rows = DAY_READINGS * ITEMS
    client(
        container,
        SEED.format(
            ledger=ledger,
            first=FIRST_MS,
            step=READING_MS,
            items=ITEMS,
            start=start_day * day_rows,
            count=days * day_rows,
        ),
    )


@pytest.fixture(scope="module")
def clickhouse() -> Iterator[str]:
    timings = {}
    container = f"snapshot-rows-{uuid4().hex[:12]}"
    started = time.monotonic()
    deadline = started + 180
    present = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=180).returncode == 0
    timings["image_inspect"] = time.monotonic() - started
    started = time.monotonic()
    if not present:
        subprocess.run(
            ["docker", "pull", IMAGE], check=True, capture_output=True, timeout=max(0.001, deadline - time.monotonic())
        )
    timings["image_pull"] = time.monotonic() - started
    started = time.monotonic()
    subprocess.run(
        ["docker", "run", "-d", "--name", container, IMAGE],
        check=True,
        capture_output=True,
        timeout=max(0.001, deadline - time.monotonic()),
    )
    timings["container_start"] = time.monotonic() - started
    try:
        started = time.monotonic()
        deadline = started + 60
        ready = ["docker", "exec", container, "clickhouse-client", "-q", "SELECT 1"]
        while subprocess.run(ready, capture_output=True, timeout=30).returncode:
            assert time.monotonic() < deadline, "ClickHouse never became ready"
            time.sleep(0.5)
        timings["readiness"] = time.monotonic() - started
        started = time.monotonic()
        client(container, f"CREATE DATABASE IF NOT EXISTS swarm; {metrics_ledger.SNAPSHOTS.ddl()}")
        timings["ddl"] = time.monotonic() - started
        for ledger in LEDGERS:
            started = time.monotonic()
            seed(container, ledger, 0, DAYS)
            timings[f"seed_{ledger}"] = time.monotonic() - started
        if folder := os.environ.get("PROOF_REPORT_DIR"):
            report = Path(folder) / "clickhouse-startup.json"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({"image_present": present, "seconds": timings}))
        yield container
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=True, capture_output=True, timeout=60)


def day_panel(container: str, indexed: int) -> tuple[list[dict], int]:
    until = FIRST_MS + (DAYS - 1) * DAY_READINGS * READING_MS
    sql = DAY_PANEL.format(since=until - DAY_READINGS * READING_MS, until=until, indexed=indexed)
    answer = json.loads(client(container, sql))
    return answer["data"], answer["statistics"]["rows_read"]


@pytest.mark.docker
@pytest.mark.feature("ledger-snapshots-read-by-time")
def test_a_day_of_snapshots_reads_a_tenth_of_the_rows_and_the_same_numbers(clickhouse: str) -> None:
    whole, all_rows = day_panel(clickhouse, indexed=0)
    found, rows = day_panel(clickhouse, indexed=1)
    assert len(found) == DAY_READINGS
    assert found == whole
    assert rows * 10 <= all_rows, f"the day read {rows} rows, the whole ledger {all_rows}"


@pytest.mark.docker
@pytest.mark.feature("ledger-snapshots-read-by-time")
def test_a_replayed_day_is_counted_once_and_still_read_by_time_after_a_merge(clickhouse: str) -> None:
    seed(clickhouse, "alpha", DAYS - 2, 1)
    client(clickhouse, "OPTIMIZE TABLE swarm.ledger_snapshots FINAL")
    total = client(clickhouse, "SELECT count() FROM swarm.ledger_snapshots")
    assert int(total) == len(LEDGERS) * DAYS * DAY_READINGS * ITEMS
    whole, all_rows = day_panel(clickhouse, indexed=0)
    found, rows = day_panel(clickhouse, indexed=1)
    assert found == whole
    assert {row["readings"] for row in found} == {str(ITEMS)}
    assert rows * 10 <= all_rows


@pytest.mark.feature("ledger-snapshots-read-by-time")
def test_a_container_start_slower_than_the_time_limit_does_not_fail_the_day_of_snapshots(tmp_path: Path) -> None:
    data = [{"ledger": "alpha", "ts_ms": str(at), "readings": str(ITEMS), "open": 1} for at in range(DAY_READINGS)]
    for indexed, rows_read in enumerate((100, 10)):
        answer = {"data": data, "statistics": {"rows_read": rows_read}}
        (tmp_path / f"answer-{indexed}.json").write_text(json.dumps(answer))
    docker = tmp_path / "docker"
    docker.write_text(SLOW_DOCKER)
    docker.chmod(0o755)
    case = f"{Path(__file__).relative_to(ROOT)}::{test_a_day_of_snapshots_reads_a_tenth_of_the_rows_and_the_same_numbers.__name__}"
    options = ["-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--timeout=5", "--timeout-method=thread"]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", *options, case],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "ANSWERS": str(tmp_path),
            "PROOF_REPORT_DIR": str(tmp_path / "proof"),
        },
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout


@pytest.mark.feature("ledger-snapshots-read-by-time")
def test_the_snapshots_table_is_born_with_the_time_index_the_writer_never_asks_for() -> None:
    check = snapshots_time_index.born
    assert fresh_proof.CHECKS["snapshots-time-index"] is check
    assert check()
    plain = replace(metrics_ledger.SNAPSHOTS, time_index=False)
    with patch.object(metrics_ledger, "SNAPSHOTS", plain):
        assert not check()
    with patch.object(metrics_ledger, "EVENTS", metrics_ledger.SNAPSHOTS):
        assert not check()
